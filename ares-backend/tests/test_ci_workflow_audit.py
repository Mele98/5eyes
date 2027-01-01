"""Sprint U-53 (Roadmap-Punkt 53, 2026-06-04): CI-Workflow Drift-Schutz.

Pre-U-53
--------
Roadmap-Notiz "Backend-Tests CI ohne pip-Cache, 12 min". Audit ergab:
pip-Cache war seit U-P54 (setup-python@v6 Bump, 2026-05-24) bereits
aktiv. U-53 ist also Coverage-Gap (analog U-58/U-62/U-43).

Post-U-53
---------
- pip-Cache + cache-dependency-path verifiziert (war schon da)
- concurrency-group hinzugefuegt (canceled stale Runs bei Push-Storm)
- Frontend vitest-Job hinzugefuegt (npm-Cache + build + vitest run)
- Audit-Tests dass Workflow konsistent bleibt

Diese Tests parsen .github/workflows/test.yml und assert YAML-Struktur.
"""
from __future__ import annotations

import re

import sys
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test.yml"


@pytest.fixture(scope="module")
def workflow_yaml() -> dict:
    import yaml
    if not WORKFLOW_PATH.exists():
        pytest.skip(f"Workflow {WORKFLOW_PATH} nicht gefunden.")
    return yaml.safe_load(WORKFLOW_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def workflow_text() -> str:
    return WORKFLOW_PATH.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Pip-Cache aktiviert (KERN-Audit U-53)
# ---------------------------------------------------------------------------

def test_setup_python_uses_pip_cache(workflow_yaml):
    """setup-python@v6 muss cache:pip + cache-dependency-path haben."""
    jobs = workflow_yaml["jobs"]
    # F0-3: die Suite laeuft in den Shard-/Plan-/Wallclock-Jobs; jeder Job,
    # der requirements installiert, braucht den pip-Cache.
    for job_id in ("backend-test-plan", "backend-test-shard", "backend-test-wallclock", "backend-foundation-sentinel"):
        setup_step = next(
            s for s in jobs[job_id]["steps"]
            if s.get("uses", "").startswith("actions/setup-python@")
        )
        with_config = setup_step.get("with", {})
        assert with_config.get("cache") == "pip", (
            f"pip-Cache fehlt in {job_id} — CI lädt requirements jedes Mal neu."
        )
        assert with_config.get("cache-dependency-path").split() == [  # Laufzeit + Dev (C-G1-13)
            "ares-backend/requirements.txt", "ares-backend/requirements-dev.txt"]


def test_setup_python_version_at_v6():
    """Drift-Schutz: setup-python sollte mindestens v6 sein (Node-20-Migration)."""
    text = WORKFLOW_PATH.read_text(encoding="utf-8")
    # H-217 C-G1-04: auf einen 40-Hex-Commit gepinnt, Version im Kommentar.
    assert re.search(r"actions/setup-python@[0-9a-f]{40} # v6", text)


def test_checkout_uses_v5():
    """Drift-Schutz: actions/checkout@v5 (Node-20)."""
    text = WORKFLOW_PATH.read_text(encoding="utf-8")
    assert re.search(r"actions/checkout@[0-9a-f]{40} # v5", text)  # H-217 C-G1-04


# ---------------------------------------------------------------------------
# Concurrency-Group (U-53 NEU)
# ---------------------------------------------------------------------------

def test_concurrency_group_set(workflow_yaml):
    """U-53: concurrency canceled stale Runs bei Push-Storm."""
    assert "concurrency" in workflow_yaml
    concurrency = workflow_yaml["concurrency"]
    assert "group" in concurrency
    assert concurrency.get("cancel-in-progress") is True


def test_concurrency_group_includes_ref(workflow_yaml):
    """Group muss github.ref enthalten damit unterschiedliche Branches
    parallel laufen."""
    group = workflow_yaml["concurrency"]["group"]
    assert "github.ref" in group


# ---------------------------------------------------------------------------
# Backend pytest-Job
# ---------------------------------------------------------------------------

def test_pytest_job_runs_on_ubuntu(workflow_yaml):
    assert workflow_yaml["jobs"]["pytest"]["runs-on"] == "ubuntu-latest"


def test_pytest_job_has_timeout(workflow_yaml):
    """Timeout-Schutz: stuck-Tests blockieren nicht CI fuer immer.

    2026-06-08 von 15 auf 30 erhoeht: Backend-Suite ueber 3400 Tests
    gewachsen (Stage 9 + PDF-Audit + Bug-Sprint), 15min wurde knapp.

    2026-08-19 von 30 auf 90 erhoeht: PR #374 brachte die Suite auf 5991
    Tests; ausserdem laeuft der Job jetzt zweistufig (schneller blockierender
    Korrektheits-Lauf ohne Coverage + separater, nicht-blockierender
    Coverage-Lauf mit eigenem 60min-Timeout innerhalb desselben Jobs) --
    siehe .github/workflows/test.yml Job-Kommentar fuer die volle
    Root-Cause-Analyse (Coverage-Instrumentierung haengte reproduzierbar
    NUR auf dem Linux-CI-Runner, lokal dreimal bestaetigt unauffaellig).

    2026-10-05 von 90 auf 150 erhoeht: der JOB-Timeout umklammert BEIDE
    Schritte zusammen. Der blockierende Korrektheits-Lauf allein braucht
    inzwischen beobachtet ~28-31min (weiter gewachsene Suite) statt der
    urspruenglich budgetierten ~20-25min; zusammen mit Setup/Install und
    bis zu 60min fuer den nicht-blockierenden Coverage-Schritt ueberschritt
    die Summe wiederholt die 90min-Grenze. GitHub Actions cancelt dann den
    GESAMTEN Job -- auch den laengst erfolgreich abgeschlossenen
    Korrektheits-Lauf (beobachtet an PR #525/#527 mit identischem Muster:
    "0 failed" in den Logs, Job-Conclusion trotzdem "cancelled"). Siehe
    .github/workflows/test.yml Job-Kommentar.

    2026-10-17 von 150 auf 200 erhoeht: Korrektheits-Lauf inzwischen
    ~45-80min (Suite >8100 Tests, SAA-Resampling), plus bis zu 60min
    Coverage; Run 38964294815 wurde nach gruenem Gate im Coverage-Schritt
    vom Job-Limit abgebrochen.

    2026-10-24 (F0-3): die Suite laeuft in 8 parallelen Shards (je
    `-n auto --dist loadfile`); ein Shard braucht ~8-20 min, Limit 60.
    Der Job `pytest` ist nur noch das Aggregat (Vollstaendigkeits-Gate).
    """
    assert workflow_yaml["jobs"]["backend-test-shard"].get("timeout-minutes") == 60
    assert workflow_yaml["jobs"]["backend-test-wallclock"].get("timeout-minutes") == 30
    assert workflow_yaml["jobs"]["pytest"].get("timeout-minutes") == 15


def test_pytest_uses_python_3_12(workflow_yaml):
    matrix = workflow_yaml["jobs"]["pytest"]["strategy"]["matrix"]
    assert "3.12" in matrix["python-version"]


def test_pytest_runs_with_coverage(workflow_text):
    assert "--cov=services" in workflow_text
    assert "--cov=routers" in workflow_text
    assert "--cov=schemas" in workflow_text
    assert "--cov=models" in workflow_text
    # F0-3: Shards schreiben Rohdaten, der Combine-Job erzeugt das XML.
    assert "coverage combine" in workflow_text
    assert "coverage xml -o coverage.xml" in workflow_text


def test_pytest_maxfail_50(workflow_text):
    """maxfail=50: bricht bei Totalschaden (z.B. Importfehler) frueh ab --
    Resource-Schutz --, versteckt aber echte Wechselwirkungen nicht mehr.

    CI-COVERAGE-ON-PUSH (2026-10-18): Mit maxfail=5 brach der kombinierte
    Integrationslauf (Run 39082332916) nach 5 Fehlern ab; lokal zeigten sich
    danach 9 Fehler, und test_performance_budget lief auf PR #619 nie."""
    assert "--maxfail=50" in workflow_text
    assert "--maxfail=5 " not in workflow_text and not workflow_text.rstrip().endswith("--maxfail=5")


def test_pytest_uploads_coverage_artifact(workflow_yaml):
    """CI-COVERAGE-ON-PUSH (2026-10-18): Coverage ist nicht blockierend und
    laeuft nur nach Merge (push); das PR-Gate faehrt die Suite genau EINMAL.

    F0-3 (2026-10-24): Coverage-Shards (6x xdist) + Combine-Job, der genau
    einen Report hochlaedt. Das Gate (Shards) laeuft ohne --cov und laedt
    seine JUnit-Ergebnisse hoch."""
    jobs = workflow_yaml["jobs"]
    for job_id in ("coverage", "coverage-combine"):
        assert jobs[job_id]["if"].startswith("github.event_name == 'push'")
        assert jobs[job_id]["continue-on-error"] is True
    combine_uploads = [
        s for s in jobs["coverage-combine"]["steps"]
        if s.get("uses", "").startswith("actions/upload-artifact@")
    ]
    assert len(combine_uploads) == 1
    shard_job = jobs["backend-test-shard"]
    shard_runs = [
        s.get("run", "") for s in shard_job["steps"]
        if "pytest tests/" in s.get("run", "") and "--collect-only" not in s.get("run", "")
    ]
    assert len(shard_runs) == 1 and "--cov" not in shard_runs[0]
    assert any(
        s.get("uses", "").startswith("actions/upload-artifact@")
        for s in shard_job["steps"]
    )  # JUnit + Selektion


# ---------------------------------------------------------------------------
# F0-3: paralleles Gate (Shards x xdist) ohne Testverlust
# ---------------------------------------------------------------------------

_PINNING = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "OPENBLAS_CORETYPE": "Haswell",
}


@pytest.mark.parametrize(
    "job_id", ["backend-test-plan", "backend-test-shard", "backend-test-wallclock", "backend-foundation-sentinel", "coverage"]
)
def test_test_jobs_keep_determinism_pinning(workflow_yaml, job_id):
    """Thread-Pinning + fixer OpenBLAS-Kernel auf Job-Ebene, damit jeder
    xdist-Worker sie erbt (Golden-Snapshot-ULP-Flake 2026-09-09/16)."""
    env = workflow_yaml["jobs"][job_id].get("env", {})
    for key, value in _PINNING.items():
        assert env.get(key) == value, (job_id, key)


def test_shards_run_parallel_per_file(workflow_yaml):
    job = workflow_yaml["jobs"]["backend-test-shard"]
    assert job["strategy"]["matrix"]["group"] == [1, 2, 3, 4, 5, 6, 7, 8]
    assert job["strategy"]["fail-fast"] is False
    run = next(s["run"] for s in job["steps"] if "-n auto" in s.get("run", ""))
    assert "--dist loadfile" in run
    assert '-m "not wallclock_budget and not wallclock"' in run
    assert "--splits 8" in job["env"]["SPLIT_ARGS"]


def test_wallclock_budget_tests_run_serially(workflow_yaml):
    job = workflow_yaml["jobs"]["backend-test-wallclock"]
    run = next(s["run"] for s in job["steps"] if "-m wallclock_budget" in s.get("run", "") and "--collect-only" not in s["run"])
    assert "-p no:xdist" in run and "-n " not in run


def test_aggregate_check_keeps_its_name_and_gates_completeness(workflow_yaml):
    """Pflicht-Check-Name "Backend Tests (3.12)" bleibt stabil (Tooling)."""
    job = workflow_yaml["jobs"]["pytest"]
    assert job["name"] == "Backend Tests"
    assert job["strategy"]["matrix"]["python-version"] == ["3.12"]
    assert set(job["needs"]) == {
        "backend-test-plan", "backend-test-shard", "backend-test-wallclock", "backend-foundation-sentinel"}
    assert job["if"] == "always()"
    runs = " ".join(s.get("run", "") for s in job["steps"])
    assert "scripts/ci_test_shard_gate.py" in runs
    assert 'test "$SHARDS" = success' in runs


# ---------------------------------------------------------------------------
# Vitest-Job (U-53 NEU)
# ---------------------------------------------------------------------------

def test_vitest_job_exists(workflow_yaml):
    """U-53: Frontend Reporting Sub-App muss in CI laufen."""
    assert "vitest" in workflow_yaml["jobs"]


def test_vitest_uses_npm_cache(workflow_yaml):
    vitest_job = workflow_yaml["jobs"]["vitest"]
    setup_step = next(
        s for s in vitest_job["steps"]
        if s.get("uses", "").startswith("actions/setup-node@")
    )
    with_config = setup_step.get("with", {})
    assert with_config.get("cache") == "npm"
    assert "package-lock.json" in with_config.get("cache-dependency-path", "")


def test_vitest_runs_build_then_test(workflow_text):
    """Build laeuft VOR vitest (fuer U-56 Bundle-Size-Tests)."""
    build_idx = workflow_text.find("npm run build")
    vitest_idx = workflow_text.find("npx vitest run")
    assert build_idx != -1
    assert vitest_idx != -1
    assert build_idx < vitest_idx


def test_vitest_uses_npm_ci(workflow_text):
    """npm ci (reproducible installs) statt npm install."""
    assert "npm ci" in workflow_text


def test_vitest_job_timeout(workflow_yaml):
    """Vitest darf nicht ewig laufen."""
    # N-858-4: +Playwright/Chromium fuer den H5-Verhaltenstest (15). CH-RC 27.11.2026:
    # 25 -- der Job lief mit den Pflicht-Browsertests 14-15 min und wurde nach
    # gruenen Schritten am 15-min-Limit abgebrochen (ROL-b, C-COMP-02 #947/#948).
    assert workflow_yaml["jobs"]["vitest"].get("timeout-minutes") == 25
    assert workflow_yaml["jobs"]["vitest-browser-2"].get("timeout-minutes") == 25


def test_frontend_required_check_aggregates_both_frontend_jobs(workflow_yaml):
    """CI-Fix Release-PR #1086: die Browser-Pflichttests laufen in zwei Jobs;
    der Pflicht-Check "Frontend Reporting Tests" (Branch-Schutz develop) ist
    der Aggregat-Job und nur gruen, wenn beide Teiljobs gruen sind."""
    jobs = workflow_yaml["jobs"]
    names = [job.get("name") for job in jobs.values()]
    assert names.count("Frontend Reporting Tests") == 1
    gate = jobs["vitest-gate"]
    assert gate["name"] == "Frontend Reporting Tests"
    assert set(gate["needs"]) == {"vitest", "vitest-browser-2"}
    assert gate["if"] == "always()"
    run = " ".join(s.get("run", "") for s in gate["steps"])
    assert 'test "$PART1" = success' in run and 'test "$PART2" = success' in run


def test_every_frontend_playwright_step_sits_in_a_gated_job(workflow_yaml):
    """Jeder Playwright-Pflichtschritt der beiden Frontend-Teiljobs bleibt
    hinter dem Pflicht-Check (kein Schritt in einen ungegateten Job verschoben)."""
    jobs = workflow_yaml["jobs"]
    gated = set(jobs["vitest-gate"]["needs"])
    for job_id, job in jobs.items():
        if not str(job.get("name", "")).startswith("Frontend Reporting Tests ("):
            continue
        assert job_id in gated, job_id
    steps = [s for j in gated for s in jobs[j]["steps"] if "Playwright Pflicht)" in s.get("name", "")]
    assert len(steps) >= 26  # Stand 2026-12-20 (Integration #1086)
    for step in steps:
        assert step.get("env", {}).get("ARES_REQUIRE_PLAYWRIGHT") == "1", step["name"]


# ---------------------------------------------------------------------------
# Triggers (push + pull_request)
# ---------------------------------------------------------------------------

def test_workflow_triggers_on_develop_push(workflow_yaml):
    # PyYAML parsed 'on:' als True (key reserved) — wir nutzen rohen Zugriff
    on_config = workflow_yaml.get("on") or workflow_yaml.get(True)
    push_branches = on_config["push"]["branches"]
    assert "develop" in push_branches
    assert "main" in push_branches


def test_workflow_triggers_on_codex_branches(workflow_yaml):
    """Codex' rapid-fire Branches sollen CI triggern."""
    on_config = workflow_yaml.get("on") or workflow_yaml.get(True)
    push_branches = on_config["push"]["branches"]
    assert any("codex" in str(b) for b in push_branches)


def test_workflow_triggers_on_pull_request_to_main(workflow_yaml):
    on_config = workflow_yaml.get("on") or workflow_yaml.get(True)
    pr_branches = on_config["pull_request"]["branches"]
    assert "develop" in pr_branches
    assert "main" in pr_branches


# ---------------------------------------------------------------------------
# Postgres-RLS-Job -- alle Live-Postgres-Testdateien tatsaechlich verdrahtet
# ---------------------------------------------------------------------------

def _postgres_rls_run_command(workflow_yaml: dict) -> str:
    job = workflow_yaml["jobs"]["postgres-rls"]
    run_step = next(s for s in job["steps"] if "run" in s and "pytest" in s["run"])
    return run_step["run"]


def test_postgres_rls_job_exists(workflow_yaml):
    assert "postgres-rls" in workflow_yaml["jobs"]


def test_postgres_rls_adversarial_test_is_wired_in(workflow_yaml):
    assert "tests/test_postgres_rls_adversarial.py" in _postgres_rls_run_command(workflow_yaml)


def test_authten07_login_guard_test_is_wired_in(workflow_yaml):
    assert "tests/test_authten07_login_guard_postgres_ddl.py" in _postgres_rls_run_command(workflow_yaml)


def test_rls_dynamic_table_coverage_guard_is_wired_in(workflow_yaml):
    """RLS-COVERAGE-GUARD-NOT-WIRED-IN-CI-001 (Kontrollrunde 2026-09-27):
    dieser Guard wurde am 2026-08-17 explizit gebaut, um zu verhindern, dass
    eine neue tenant_id-Tabelle unbemerkt ohne RLS-Policy durchrutscht --
    lief seither aber in KEINEM CI-Job, nur lokal bei manuell gesetztem
    POSTGRES_TEST_DATABASE_URL. Der selbst dokumentierte Zweck war damit nie
    tatsaechlich durchgesetzt. Dieser Test schuetzt dagegen, dass die
    Verdrahtung je wieder stillschweigend verschwindet."""
    assert "tests/test_rls_dynamic_table_coverage_guard.py" in _postgres_rls_run_command(workflow_yaml)


def test_postgres_money_bigint_live_test_is_wired_in(workflow_yaml):
    """MONEY-COLUMN-WIDTH-001: der BIGINT-Beleg (CHF 50 Mio. speicherbar) laeuft
    nur gegen echtes Postgres und wird ohne diese Verdrahtung uebersprungen."""
    assert "tests/test_postgres_money_bigint_live.py" in _postgres_rls_run_command(workflow_yaml)


def test_coverage_job_uses_sysmon_and_16_shards(workflow_yaml):
    """Coverage-Shards liefen mit dem klassischen Tracer in den 90-min-Timeout.
    sys.monitoring plus 16 Shards haelt den nicht blockierenden Job im Rahmen."""
    job = workflow_yaml["jobs"]["coverage"]
    assert job["env"].get("COVERAGE_CORE") == "sysmon"
    assert job["strategy"]["matrix"]["group"] == list(range(1, 17))
    run = next(s["run"] for s in job["steps"] if "--cov=" in s.get("run", ""))
    assert "--splits 16" in run
    assert job["continue-on-error"] is True


def test_postgres_rls_database_name_is_consistent(workflow_yaml):
    """Service-DB, Health-Check und Test-URL nennen dieselbe DB `ares_rls`."""
    job = workflow_yaml["jobs"]["postgres-rls"]
    service = job["services"]["postgres"]
    assert service["env"]["POSTGRES_DB"] == "ares_rls"
    assert '--health-cmd "pg_isready -U postgres -d ares_rls"' in service["options"]
    run_step = next(s for s in job["steps"] if "run" in s and "pytest" in s["run"])
    url = run_step["env"]["POSTGRES_TEST_DATABASE_URL"]
    assert url.rsplit("/", 1)[-1] == "ares_rls"


# ---------------------------------------------------------------------------
# CI-ARTIFACT-UPLOAD-001: transiente Upload-Fehler (Run 40775202093, Shard 7:
# "Failed to FinalizeArtifact: ECONNRESET" nach 991 gruenen Tests) duerfen den
# Pflicht-Check nicht rot faerben; ein zweiter Fehlschlag bleibt rot.
# ---------------------------------------------------------------------------

_GATE_UPLOAD_JOBS = ("backend-test-plan", "backend-test-shard", "backend-test-wallclock", "backend-foundation-sentinel", "pytest")


def _uploads(job: dict) -> list[dict]:
    return [s for s in job["steps"] if s.get("uses", "").startswith("actions/upload-artifact@")]


@pytest.mark.parametrize("job_id", _GATE_UPLOAD_JOBS)
def test_gate_artifact_upload_is_retried_once(workflow_yaml, job_id):
    steps = workflow_yaml["jobs"][job_id]["steps"]
    first, retry = _uploads(workflow_yaml["jobs"][job_id])
    # Erster Versuch: Fehlschlag haelt den Job nicht an, wird aber als outcome sichtbar.
    assert first.get("id") and first.get("continue-on-error") is True
    condition = f"steps.{first['id']}.outcome == 'failure'"
    assert condition in retry.get("if", "") and retry["if"].startswith("always()")
    # Zweiter Versuch: gleicher Name (Aggregat/Download unveraendert), ersetzt
    # ein evtl. halb finalisiertes Artefakt, und ist NICHT continue-on-error.
    assert "continue-on-error" not in retry
    assert retry["with"]["name"] == first["with"]["name"]
    assert retry["with"]["path"] == first["with"]["path"]
    assert retry["with"].get("overwrite") is True
    assert steps.index(first) < steps.index(retry)
    # Kurze Pause zwischen den Versuchen, nur im Fehlerfall.
    pause = steps[steps.index(retry) - 1]
    assert condition in pause.get("if", "") and "sleep" in pause.get("run", "")


def test_gate_upload_retry_uses_only_the_official_action(workflow_yaml):
    for job_id in _GATE_UPLOAD_JOBS:
        for step in workflow_yaml["jobs"][job_id]["steps"]:
            uses = step.get("uses", "")
            assert not uses or uses.startswith(("actions/", "./")), (job_id, uses)


def test_aggregate_gate_expects_every_matrix_run(workflow_yaml):
    """Der Gate kennt die erwarteten Teilergebnisse und meldet ein fehlendes
    Artefakt als Infrastruktur-Fehler statt als hunderte Folgebefunde."""
    groups = workflow_yaml["jobs"]["backend-test-shard"]["strategy"]["matrix"]["group"]
    expected = ",".join([f"shard-{g}" for g in groups] + ["wallclock"])
    runs = " ".join(s.get("run", "") for s in workflow_yaml["jobs"]["pytest"]["steps"])
    assert f"--expected-runs {expected}" in runs


def test_sqlcipher_job_runs_real_driver_tests_and_is_pinned(workflow_yaml):
    """SQLCIPHER-ENGINE-POOL-001 (Pruefrunde #861): der SQLCipher-Pfad brach mit
    der gepinnten SQLAlchemy-Version beim Engine-Aufbau ab, unbemerkt, weil kein
    Job den echten Treiber installierte. Der Job muss den gepinnten Treiber mit
    Hashes installieren, die Tests erzwingen (kein stilles Ueberspringen) und auf
    Linux UND Windows (Release-Plattform) laufen."""
    import re

    job = workflow_yaml["jobs"]["sqlcipher-real-encryption"]
    assert set(job["strategy"]["matrix"]["os"]) == {"ubuntu-latest", "windows-latest"}
    assert job["env"]["ARES_REQUIRE_SQLCIPHER"] == "1"
    runs = "\n".join(s.get("run", "") for s in job["steps"])
    assert "pip install -r requirements-dev.txt" in runs
    assert "--require-hashes --only-binary=:all: -r requirements-sqlcipher.txt" in runs
    assert "tests/test_sqlcipher_engine_roundtrip.py" in runs

    pinned = (BACKEND_ROOT / "requirements-sqlcipher.txt").read_text(encoding="utf-8")
    assert re.search(r"^sqlcipher3==\d+\.\d+\.\d+ \\$", pinned, re.MULTILINE), "sqlcipher3 exakt pinnen"
    assert len(re.findall(r"--hash=sha256:[0-9a-f]{64}", pinned)) >= 2


def test_every_postgres_live_test_is_wired_into_the_postgres_job(workflow_yaml):
    """H-226 B1: Live-Tests gegen PostgreSQL werden ohne
    POSTGRES_TEST_DATABASE_URL uebersprungen. Steht eine Datei nicht im
    postgres-rls-Job, ist ihr Nachweis in der CI stillschweigend leer."""
    job = workflow_yaml["jobs"]["postgres-rls"]
    commands = " ".join(step.get("run", "") for step in job["steps"])
    live_files = sorted(p.name for p in (REPO_ROOT / "ares-backend" / "tests").glob("test_postgres_*live*.py"))
    assert live_files
    missing = [name for name in live_files if f"tests/{name}" not in commands]
    assert not missing, missing


def test_e4_postgres_index_conflict_case_is_wired_into_the_postgres_job(workflow_yaml):
    """E-4: der PG-Fall steht nicht in einer test_postgres_*live*-Datei und wird ohne
    POSTGRES_TEST_DATABASE_URL uebersprungen; der Waechter oben sieht ihn deshalb nicht."""
    node = "tests/test_e4_parallel_first_generate_conflict.py::test_real_index_violation_is_recognised_on_postgres"
    assert node in _postgres_rls_run_command(workflow_yaml)
    source = (BACKEND_ROOT / "tests" / "test_e4_parallel_first_generate_conflict.py").read_text(encoding="utf-8")
    assert "def test_real_index_violation_is_recognised_on_postgres(" in source


def test_hsm_pkcs11_live_test_is_mandatory_in_ci(workflow_yaml):
    """H-226 B2b: der HSM-Test laeuft ohne Bibliothek nur als Skip; in CI ist er
    Pflicht (SoftHSM2-Token, ARES_PKCS11_TEST_REQUIRED=1)."""
    steps = workflow_yaml["jobs"]["postgres-rls"]["steps"]
    step = next(s for s in steps if "tests/test_h226_b2b_pkcs11_hsm_live.py" in s.get("run", ""))
    assert step["env"]["ARES_PKCS11_TEST_REQUIRED"] == "1"
    assert "tests/test_h226_b9b_release_signing_hsm_live.py" in step["run"]  # B9, AC-61
    assert "softhsm2-util --init-token" in step["run"]
    assert "--require-hashes" in step["run"]
