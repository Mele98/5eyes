"""H-226 B1c (§7.1): Server-Image, Laufzeit-Lock und Beispiel-Deployment.

Statisch (ohne Docker); den echten Build und Start belegt der CI-Workflow
``container_build.yml``.

* Basis-Images per Digest; Laufzeit ohne Build-Werkzeuge, Shell, Tests, .env;
  unprivilegierter Benutzer; Serverprofil an; keine Geheimnisse im Image.
* ``requirements-server.lock``: jede Laufzeit-Pin, nur hashgebunden, exakte
  Teilmenge der auditierten ``requirements-release.lock``, keine Build-Pakete.
* Beispiel-Deployment: read-only Root-Dateisystem, keine Privilegien, Image
  per Digest, Geheimnisse nur aus Secrets, Institutswerte als Platzhalter.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
DOCKERFILE = BACKEND / "container" / "Dockerfile"
DOCKERIGNORE = REPO / ".dockerignore"
SERVER_LOCK = BACKEND / "requirements-server.lock"
RELEASE_LOCK = BACKEND / "requirements-release.lock"
DEPLOYMENT = REPO / "docs" / "bank" / "deployment-beispiel.yaml"
SECRETISH = re.compile(r"SECRET|PASSWORD|KEK|TOKEN|DATABASE_URL|PRIVATE", re.IGNORECASE)


def _stages(text: str) -> list[list[str]]:
    stages: list[list[str]] = [[]]
    for raw in text.replace("\\\n", " ").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.upper().startswith("FROM "):
            stages.append([])
        stages[-1].append(line)
    return stages


@pytest.fixture(scope="module")
def dockerfile() -> str:
    return DOCKERFILE.read_text(encoding="utf-8")


def test_base_images_are_pinned_by_digest(dockerfile):
    args = dict(re.findall(r"^ARG (\w+_IMAGE)=(\S+)$", dockerfile, re.MULTILINE))
    assert set(args) == {"PYTHON_IMAGE", "NODE_IMAGE"}
    for value in args.values():
        assert re.fullmatch(r"[a-z0-9.\-/]+:[\w.\-]+@sha256:[0-9a-f]{64}", value), value
    for line in re.findall(r"^FROM (\S+)", dockerfile, re.MULTILINE):
        assert line in {"${PYTHON_IMAGE}", "${NODE_IMAGE}"}, line


def test_runtime_stage_is_minimal_and_unprivileged(dockerfile):
    runtime = _stages(dockerfile)[-1]
    joined = "\n".join(runtime)
    assert runtime[0] == "FROM ${PYTHON_IMAGE} AS runtime"
    users = [line for line in runtime if line.startswith("USER ")]
    assert users == ["USER 10001:10001"]
    assert runtime.index("USER 10001:10001") > max(i for i, l in enumerate(runtime) if l.startswith("RUN"))
    assert "SERVER_PROFILE=true" in joined
    for tool in ("apt-get install", "pip install", "npm ", "gcc", "git "):
        assert tool not in joined, tool
    removed = next(line for line in runtime if line.startswith('RUN ["/usr/bin/rm"'))
    for shell in ("/usr/bin/sh", "/usr/bin/bash", "/usr/bin/dash", "/bin/sh", "/bin/bash"):
        assert f'"{shell}"' in removed
    assert runtime[-2:] == ['ENTRYPOINT ["python"]',
                            'CMD ["-m", "uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000", "--no-proxy-headers"]']


def test_no_secret_is_baked_into_the_image(dockerfile):
    for line in dockerfile.splitlines():
        if line.strip().startswith(("ENV", "ARG")) or "=" in line and not line.strip().startswith("#"):
            names = re.findall(r"\b([A-Z][A-Z0-9_]*)=", line)
            assert not [n for n in names if SECRETISH.search(n)], line


def test_dependencies_install_hash_bound_from_server_lock(dockerfile):
    assert "pip install --require-hashes --no-deps -r /tmp/requirements-server.lock" in dockerfile
    assert "requirements-release.lock" not in dockerfile.split("FROM ${PYTHON_IMAGE} AS python-deps")[1]


def test_build_context_is_an_allowlist():
    lines = [l.strip() for l in DOCKERIGNORE.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")]
    assert lines[0] == "**"
    for excluded in ("ares-backend/tests/", "**/.env", "**/*.db", "**/node_modules/", "**/*.key", "**/*.pem"):
        assert excluded in lines, excluded


# ---------------------------------------------------------------------------
# Laufzeit-Lock
# ---------------------------------------------------------------------------

def _lock(path: Path) -> dict[tuple[str, str], set[str]]:
    packages: dict[tuple[str, str], set[str]] = {}
    current = None
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.\-]+)==([^ \\;]+)", line)
        if match:
            current = (match.group(1).lower().replace("_", "-"), match.group(2))
            packages.setdefault(current, set())
            continue
        digest = re.search(r"--hash=sha256:([0-9a-f]{64})", line)
        if digest and current:
            packages[current].add(digest.group(1))
    return packages


def _pins(path: Path) -> dict[str, str]:
    pins = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        match = re.match(r"^([A-Za-z0-9_.\-]+)(\[[^\]]+\])?==(\S+)", line.strip())
        if match:
            pins[match.group(1).lower().replace("_", "-")] = match.group(3)
    return pins


HSM_REQUIREMENTS = BACKEND / "requirements-hsm.txt"


def test_server_lock_pins_every_runtime_and_hsm_requirement():
    server = {name: version for name, version in _lock(SERVER_LOCK)}
    for req in (BACKEND / "requirements.txt", HSM_REQUIREMENTS):
        for name, version in _pins(req).items():
            assert server.get(name) == version, (req.name, name, version, server.get(name))


def test_server_lock_is_audited_release_subset_plus_exactly_the_hsm_pins():
    """Laufzeitteil = exakte Teilmenge der auditierten Release-Lock-Datei; was
    darueber hinausgeht, sind genau die Pins aus requirements-hsm.txt (eigener
    blockierender pip-audit-Schritt auf requirements-server.lock)."""
    server, release = _lock(SERVER_LOCK), _lock(RELEASE_LOCK)
    hsm = set(_pins(HSM_REQUIREMENTS).items())
    assert server and hsm
    extra = set()
    for key, hashes in server.items():
        assert hashes, key
        if key in release:
            assert hashes <= release[key], key
        else:
            extra.add(key)
    assert extra == hsm, (extra, hsm)


def test_server_lock_has_its_own_blocking_audit():
    workflow = (REPO / ".github" / "workflows" / "dependency_audit.yml").read_text(encoding="utf-8")
    assert "pip-audit -r ares-backend/requirements-server.lock --require-hashes --disable-pip" in workflow


def test_server_lock_has_no_build_only_packages():
    runtime = set(_pins(BACKEND / "requirements.txt"))
    build_only = set(_pins(BACKEND / "requirements-build.txt")) - runtime
    assert build_only
    assert not build_only & {name for name, _ in _lock(SERVER_LOCK)}


# ---------------------------------------------------------------------------
# Beispiel-Deployment
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def manifests() -> list[dict]:
    return list(yaml.safe_load_all(DEPLOYMENT.read_text(encoding="utf-8")))


def _pod_specs(manifests):
    for doc in manifests:
        if doc["kind"] in {"Deployment", "Job"}:
            yield doc, doc["spec"]["template"]["spec"]


def test_every_pod_runs_unprivileged_read_only_and_pinned(manifests):
    specs = list(_pod_specs(manifests))
    assert {d["metadata"]["name"] for d, _ in specs} == {"ares-migrate", "ares-web", "ares-worker"}
    for doc, spec in specs:
        pod = spec["securityContext"]
        assert pod["runAsNonRoot"] is True and pod["runAsUser"] == 10001, doc["metadata"]["name"]
        assert pod["seccompProfile"]["type"] == "RuntimeDefault"
        assert spec["serviceAccountName"] == "ares"
        for container in spec["containers"]:
            sec = container["securityContext"]
            assert sec == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                           "capabilities": {"drop": ["ALL"]}}
            assert container["image"] == "${ARES_IMAGE}@${ARES_IMAGE_DIGEST}"
            assert {"name": "tmp", "mountPath": "/tmp"} in container["volumeMounts"]
            for env in container.get("env", []):
                if SECRETISH.search(env["name"]):
                    assert "secretKeyRef" in env.get("valueFrom", {}), env["name"]
                    assert "value" not in env, env["name"]
            for quantity in (container["resources"]["requests"] | container["resources"]["limits"]).values():
                assert re.fullmatch(r"\$\{ARES_[A-Z_]+\}", str(quantity)), quantity


def test_process_roles_and_worker_singleton(manifests):
    by_name = {d["metadata"]["name"]: (d, s) for d, s in _pod_specs(manifests)}
    roles = {name: next(e["value"] for e in s["containers"][0]["env"] if e["name"] == "PROCESS_ROLE")
             for name, (_, s) in by_name.items()}
    assert roles == {"ares-migrate": "migrator", "ares-web": "web", "ares-worker": "worker"}
    worker, _ = by_name["ares-worker"]
    assert worker["spec"]["replicas"] == 1 and worker["spec"]["strategy"] == {"type": "Recreate"}
    web = by_name["ares-web"][1]["containers"][0]
    assert web["readinessProbe"]["httpGet"]["path"] == "/health/ready"
    assert web["livenessProbe"]["httpGet"]["path"] == "/health/live"


def test_institute_values_are_placeholders_not_defaults(manifests):
    config = next(d for d in manifests if d["kind"] == "ConfigMap")["data"]
    assert config["SERVER_PROFILE"] == "true"
    for key in ("DEPLOYMENT_MODE", "DB_POOL_SIZE", "DB_MAX_OVERFLOW", "DB_CONNECT_TIMEOUT_SECONDS",
                "DB_STATEMENT_TIMEOUT_MS", "DB_LOCK_TIMEOUT_MS", "DB_IDLE_IN_TRANSACTION_TIMEOUT_MS"):
        assert re.fullmatch(r"\$\{ARES_[A-Z_]+\}", config[key]), key
    assert next(d for d in manifests if d["kind"] == "ServiceAccount")["automountServiceAccountToken"] is False
    policy = next(d for d in manifests if d["kind"] == "NetworkPolicy")["spec"]
    assert policy["policyTypes"] == ["Ingress", "Egress"]
