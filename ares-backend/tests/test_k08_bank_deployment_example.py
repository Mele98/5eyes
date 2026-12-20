"""K-08 (Kaeuferpruefung H-282): Das Beispiel-Deployment des Instituts startet.

Befund: ``docs/bank/deployment-beispiel.yaml`` fehlten ``CORS_ORIGINS``,
``STRICT_TENANT_ISOLATION``, ``ERASURE_JOURNAL_KEY`` und
``SERVE_MAIN_FRONTEND`` sowie die Volumes fuer Loeschjournal und
HSM-Bibliothek; ein Startversuch damit scheiterte schon an der
Konfigurationspruefung. Die bisherigen Tests pruefen die Datei nur statisch
(Sicherheitskontext, Digest), nie gegen die Pflichten des Servers.

Hier wird die Datei so verwendet, wie das Institut sie verwendet: Platzhalter
durch Werte ersetzen, je Pod die Umgebung aus ConfigMap und ``env`` bilden und
damit die Konfigurationspruefung des Servers ausfuehren -- ``import config``
in einem eigenen Prozess, dieselbe Pruefung, an der Migrator, Web und Worker
beim Start scheitern. Die Umgebung des Tests wird nicht vererbt (nur
Betriebssystemwerte), eine ``.env`` gibt es im Arbeitsverzeichnis nicht.
Volumes werden durch temporaere Verzeichnisse nachgestellt: was ausserhalb
eines eingebundenen Volumes laege, existiert fuer den Prozess nicht.

Nicht belegt (braucht Cluster, PostgreSQL und HSM): der Start der Container
selbst. Den Weg «leere Datenbank -> HSM -> Web bereit» belegen
``test_k07_bank_key_bootstrap`` und ``test_postgres_k07_bank_first_install_live``.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
DEPLOYMENT = REPO / "docs" / "bank" / "deployment-beispiel.yaml"
KEY_CEREMONY = REPO / "docs" / "bank" / "erstinstallation-schluessel-beispiel.yaml"
PLACEHOLDER = re.compile(r"\$\{(ARES_[A-Z0-9_]+)\}")
LIBRARY_BYTES = b"nachgestellte pkcs11-bibliothek"
CODE = "betriebsperson-code-" + "z" * 32

# Werte des Instituts fuer die Platzhalter (frei erfunden, keine Geheimnisse).
INSTITUTE_VALUES = {
    "ARES_DEPLOYMENT_MODE": "single_company",
    "ARES_SCHEMA_COMPATIBLE_REVISIONS": "",
    "ARES_DB_RLS_TRUST_ROLE": "ares_runtime",
    "ARES_PUBLIC_ORIGIN": "https://ares.bank.example",
    "ARES_PKCS11_LIBRARY_FILE": "libhsm.so",
    "ARES_PKCS11_TOKEN_LABEL": "ares-prod",
    "ARES_PKCS11_KEY_LABEL_PREFIX": "ares-kek-",
    "ARES_KEK_CURRENT_VERSION": "v1",
    "ARES_PKCS11_TOKEN_SERIAL": "0A1B2C3D",
    "ARES_PKCS11_LIBRARY_SHA256": hashlib.sha256(LIBRARY_BYTES).hexdigest(),
    "ARES_WORKER_LEASE_SECONDS": "60",
    "ARES_WORKER_HEARTBEAT_SECONDS": "15",
    "ARES_IMAGE": "registry.bank.example/ares-server",
    "ARES_IMAGE_DIGEST": "sha256:" + "a" * 64,
    "ARES_KEK_BOOTSTRAP_POLICY": json.dumps({"request_ttl_seconds": 3600, "operators": {
        "betrieb-a": hashlib.sha256(CODE.encode()).hexdigest(), "betrieb-b": "b" * 64}}),
    "ARES_KEK_BOOTSTRAP_OPERATOR": "betrieb-a",
    "ARES_KEK_BOOTSTRAP_REQUEST_ID": "00000000-0000-4000-8000-000000000000",
}
# Was der Secret-Store des Instituts liefert: (Secret, Schluessel) -> Wert.
SECRETS = {
    ("ares-db-migrator", "url"): "postgresql+psycopg://ares_migrator:x@db.bank.example:5432/ares?sslmode=verify-full",
    ("ares-db-app", "url"): "postgresql+psycopg://ares_app:x@db.bank.example:5432/ares?sslmode=verify-full",
    ("ares-db-worker", "url"): "postgresql+psycopg://ares_worker:x@db.bank.example:5432/ares?sslmode=verify-full",
    ("ares-keys", "tenant-master-kek"): base64.urlsafe_b64encode(bytes(range(32))).decode(),
    ("ares-keys", "secret-key"): hashlib.sha256(b"k08 secret key").hexdigest(),
    ("ares-keys", "erasure-journal-key"): base64.b64encode(bytes(range(32, 64))).decode(),
    ("ares-hsm", "user-pin"): "4711-4711",
    ("ares-kek-bootstrap-a", "code"): CODE,
    ("ares-kek-bootstrap-b", "code"): CODE,
}
OS_ENV = ("PATH", "SYSTEMROOT", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR",
          "LD_LIBRARY_PATH")
PROBE = (
    "import json, config; s = config.settings; "
    "print(json.dumps({k: getattr(s, k) for k in ('server_profile', 'app_env', 'process_role', 'cors_origins', "
    "'strict_tenant_isolation', 'serve_main_frontend', 'kek_provider', 'kek_pkcs11_library', "
    "'erasure_journal_dir', 'erasure_journal_head_dir', 'public_base_url', 'hsts_enabled')}))"
)


def _render(path: Path, values: dict[str, str] | None = None) -> list[dict]:
    values = INSTITUTE_VALUES if values is None else values
    text = PLACEHOLDER.sub(lambda m: json.dumps(values.get(m[1], "5"))[1:-1], path.read_text(encoding="utf-8"))
    return [doc for doc in yaml.safe_load_all(text) if doc]


def _pods(docs: list[dict]) -> dict[str, dict]:
    return {doc["metadata"]["name"]: doc["spec"]["template"]["spec"] for doc in docs
            if doc["kind"] in {"Deployment", "Job"}}


def _pod_env(docs: list[dict], pod: dict, volumes_root: Path) -> dict[str, str]:
    """Umgebung des (einzigen) Containers: ConfigMaps aus ``envFrom``, dann
    ``env``; Secrets aus dem nachgestellten Secret-Store. Pfade unter einem
    eingebundenen Volume zeigen in dessen temporaeres Verzeichnis."""
    config_maps = {doc["metadata"]["name"]: doc["data"] for doc in docs if doc["kind"] == "ConfigMap"}
    (container,) = pod["containers"]
    env: dict[str, str] = {}
    for source in container.get("envFrom", []):
        env.update(config_maps[source["configMapRef"]["name"]])
    for item in container.get("env", []):
        if "value" in item:
            env[item["name"]] = str(item["value"])
        else:
            ref = item["valueFrom"]["secretKeyRef"]
            env[item["name"]] = SECRETS[(ref["name"], ref["key"])]
    mounts = sorted((m["mountPath"] for m in container["volumeMounts"]), key=len, reverse=True)
    for name, value in env.items():
        for mount in mounts:
            if value == mount or value.startswith(mount + "/"):
                local = volumes_root / mount.strip("/").replace("/", "_")
                local.mkdir(parents=True, exist_ok=True)
                env[name] = str(local) + value[len(mount):]
                break
    return env


def _config_check(env: dict[str, str], cwd: Path) -> subprocess.CompletedProcess:
    """Konfigurationspruefung des Servers in einem eigenen Prozess."""
    process_env = {k: v for k, v in os.environ.items() if k.upper() in OS_ENV}
    process_env.update(env, PYTHONPATH=str(BACKEND), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
    return subprocess.run([sys.executable, "-c", PROBE], cwd=str(cwd), env=process_env, capture_output=True,
                          text=True, encoding="utf-8", timeout=180)


def _start(path: Path, tmp_path: Path, *, drop: str | None = None, with_library: bool = True) -> dict[str, tuple]:
    docs = _render(path)
    if path != DEPLOYMENT:  # die Schluesselzeremonie nutzt die ConfigMap des Deployments
        docs += [doc for doc in _render(DEPLOYMENT) if doc["kind"] == "ConfigMap"]
    results = {}
    for name, pod in _pods(docs).items():
        root = tmp_path / name
        env = _pod_env(docs, pod, root)
        library = Path(env["KEK_PKCS11_LIBRARY"])
        if with_library and root in library.parents:  # nur im nachgestellten Volume, nie im Arbeitsverzeichnis
            library.write_bytes(LIBRARY_BYTES)
        if drop:
            env.pop(drop)
        cwd = root / "cwd"
        cwd.mkdir(parents=True, exist_ok=True)
        done = _config_check(env, cwd)
        results[name] = (done.returncode, done.stdout, done.stderr, env)
    return results


# ---------------------------------------------------------------------------
# Start mit dem Beispiel
# ---------------------------------------------------------------------------

def test_every_process_of_the_example_passes_the_server_config_check(tmp_path):
    results = _start(DEPLOYMENT, tmp_path)
    assert set(results) == {"ares-migrate", "ares-web", "ares-worker"}
    roles = {}
    for name, (code, out, err, env) in results.items():
        assert code == 0, f"{name}: {err[-1500:]}"
        cfg = json.loads(out.strip().splitlines()[-1])
        roles[name] = cfg["process_role"]
        assert cfg["server_profile"] is True and cfg["app_env"] == "production"
        assert cfg["cors_origins"] == ["https://ares.bank.example"]
        assert cfg["public_base_url"] == "https://ares.bank.example"
        assert cfg["strict_tenant_isolation"] is True and cfg["serve_main_frontend"] is True
        assert cfg["kek_provider"] == "pkcs11" and cfg["hsts_enabled"] is True
        assert cfg["kek_pkcs11_library"] == env["KEK_PKCS11_LIBRARY"]
    assert roles == {"ares-migrate": "migrator", "ares-web": "web", "ares-worker": "worker"}


@pytest.mark.parametrize(("variable", "fragment"), [
    ("CORS_ORIGINS", "cors_origins"),
    ("STRICT_TENANT_ISOLATION", "strict_tenant_isolation"),
    ("ERASURE_JOURNAL_KEY", "ERASURE_JOURNAL_KEY_MISSING"),
    ("ERASURE_JOURNAL_DIR", "ERASURE_JOURNAL_MISSING"),
    ("ERASURE_JOURNAL_HEAD_DIR", "ERASURE_JOURNAL_HEAD_MISSING"),
    ("DB_RLS_TRUST_ROLE", "RLS_TRUST_ROLE_MISSING"),
    ("KEK_PKCS11_PIN", "kek_pkcs11_pin"),
])
def test_the_check_is_the_real_one_a_missing_value_stops_every_process(tmp_path, variable, fragment):
    """Gegenprobe: Ohne den Wert scheitert der Start -- der Test oben prueft
    also wirklich die Pflichten des Servers und nicht nur das Einlesen."""
    for name, (code, _out, err, _env) in _start(DEPLOYMENT, tmp_path, drop=variable).items():
        assert code != 0 and fragment in err, f"{name}: {err[-800:]}"


def test_without_the_hsm_library_volume_no_process_starts(tmp_path):
    for name, (code, _out, err, _env) in _start(DEPLOYMENT, tmp_path, with_library=False).items():
        assert code != 0 and "KEK_PROVIDER_UNAVAILABLE" in err, f"{name}: {err[-800:]}"


# ---------------------------------------------------------------------------
# Volumes und Geheimnisse
# ---------------------------------------------------------------------------

def _mount_for(pod: dict, path: str) -> tuple[dict, dict] | None:
    (container,) = pod["containers"]
    volumes = {v["name"]: v for v in pod["volumes"]}
    for mount in container["volumeMounts"]:
        if path == mount["mountPath"] or path.startswith(mount["mountPath"].rstrip("/") + "/"):
            return mount, volumes[mount["name"]]
    return None


@pytest.mark.parametrize("path", [DEPLOYMENT, KEY_CEREMONY], ids=["deployment", "schluesselzeremonie"])
def test_journal_and_hsm_library_live_on_mounted_volumes(path):
    """Das Wurzeldateisystem ist nur lesbar: Loeschjournal und Kopf brauchen je
    ein eigenes persistentes Volume, die HSM-Bibliothek ein nur lesbares."""
    docs = _render(path)
    config = next(d for d in _render(DEPLOYMENT) if d["kind"] == "ConfigMap")["data"]
    claims = {d["metadata"]["name"] for d in _render(DEPLOYMENT) if d["kind"] == "PersistentVolumeClaim"}
    pods = _pods(docs)
    assert pods
    for name, pod in pods.items():
        (container,) = pod["containers"]
        assert container["securityContext"]["readOnlyRootFilesystem"] is True
        library = _mount_for(pod, config["KEK_PKCS11_LIBRARY"])
        assert library is not None, f"{name}: HSM-Bibliothek liegt in keinem Volume"
        assert library[0].get("readOnly") is True and "persistentVolumeClaim" in library[1], name
        seen = {}
        for key in ("ERASURE_JOURNAL_DIR", "ERASURE_JOURNAL_HEAD_DIR"):
            found = _mount_for(pod, config[key])
            assert found is not None, f"{name}: {key} liegt in keinem Volume"
            mount, volume = found
            assert not mount.get("readOnly") and "emptyDir" not in volume, f"{name}: {key} ist nicht persistent"
            assert volume["persistentVolumeClaim"]["claimName"] in claims, name
            seen[key] = volume["persistentVolumeClaim"]["claimName"]
        assert seen["ERASURE_JOURNAL_DIR"] != seen["ERASURE_JOURNAL_HEAD_DIR"], f"{name}: Kopf getrennt vom Journal"
        assert pod["securityContext"]["fsGroup"] == pod["securityContext"]["runAsGroup"]


@pytest.mark.parametrize("path", [DEPLOYMENT, KEY_CEREMONY], ids=["deployment", "schluesselzeremonie"])
def test_the_examples_contain_references_but_no_secrets(path):
    """Geheimnisse stehen nur als ``secretKeyRef`` in den Beispielen; jeder
    Institutswert ist ein ``${ARES_...}``-Platzhalter."""
    raw = path.read_text(encoding="utf-8")
    docs = [doc for doc in yaml.safe_load_all(PLACEHOLDER.sub("PLATZHALTER", raw)) if doc]
    assert not [doc for doc in docs if doc["kind"] == "Secret"]
    secretish = re.compile(r"(KEY|KEK|PIN|PASSWORD|SECRET|TOKEN|DATABASE_URL|CODE)$")
    plain_allowed = {"KEK_PKCS11_LIBRARY_SHA256", "KEK_PKCS11_KEY_LABEL_PREFIX", "KEK_PKCS11_TOKEN_LABEL"}
    for doc in docs:
        if doc["kind"] == "ConfigMap":
            for name in doc["data"]:
                assert name in plain_allowed or not secretish.search(name), f"Geheimnis in der ConfigMap: {name}"
    for name, pod in _pods(docs).items():
        for item in pod["containers"][0].get("env", []):
            if secretish.search(item["name"]):
                assert "value" not in item and "secretKeyRef" in item["valueFrom"], f"{name}: {item['name']}"
    assert not re.search(r"[A-Za-z0-9+/=_-]{40,}", PLACEHOLDER.sub("", raw)), "Wert, der wie ein Geheimnis aussieht"


# ---------------------------------------------------------------------------
# Schluesselzeremonie der Erstinstallation (K-07)
# ---------------------------------------------------------------------------

def test_key_ceremony_jobs_pass_the_config_check_and_run_the_bootstrap_cli(tmp_path):
    results = _start(KEY_CEREMONY, tmp_path)
    assert set(results) == {"ares-kek-bootstrap-request", "ares-kek-bootstrap-approve"}
    for name, (code, out, err, env) in results.items():
        assert code == 0, f"{name}: {err[-1500:]}"
        assert json.loads(out.strip().splitlines()[-1])["process_role"] == "migrator"
        assert env["KEK_BOOTSTRAP_CODE"] == CODE and json.loads(env["KEK_BOOTSTRAP_POLICY"])["operators"]
    pods = _pods(_render(KEY_CEREMONY))
    request, approve = (pods[n]["containers"][0] for n in ("ares-kek-bootstrap-request",
                                                           "ares-kek-bootstrap-approve"))
    assert request["args"] == ["scripts/kek_versions.py", "bootstrap-request", "--operator", "betrieb-a"]
    assert approve["args"] == ["scripts/kek_versions.py", "bootstrap-approve", "--request-id",
                               INSTITUTE_VALUES["ARES_KEK_BOOTSTRAP_REQUEST_ID"], "--operator", "betrieb-a"]

    def code_secret(container):
        return next(e for e in container["env"] if e["name"] == "KEK_BOOTSTRAP_CODE")["valueFrom"]["secretKeyRef"]

    # Zwei Personen, zwei Secrets: kein Job sieht den Code der anderen Person.
    assert code_secret(request)["name"] != code_secret(approve)["name"]
    for container in (request, approve):
        assert not any(CODE in str(arg) or "code" in str(arg).lower() for arg in container["args"])
        db = next(e for e in container["env"] if e["name"] == "DATABASE_URL")["valueFrom"]["secretKeyRef"]
        assert db["name"] == "ares-db-migrator"  # nur der Schema-Owner registriert


def test_key_ceremony_jobs_run_as_hardened_as_the_deployment():
    from scripts import kek_versions

    parser_commands = {"bootstrap-request", "bootstrap-approve"}
    for name, pod in _pods(_render(KEY_CEREMONY)).items():
        (container,) = pod["containers"]
        assert container["args"][0] == "scripts/kek_versions.py" and container["args"][1] in parser_commands
        assert container["image"] == f"{INSTITUTE_VALUES['ARES_IMAGE']}@{INSTITUTE_VALUES['ARES_IMAGE_DIGEST']}"
        assert container["securityContext"] == {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                                "capabilities": {"drop": ["ALL"]}}
        assert pod["securityContext"]["runAsNonRoot"] is True and pod["restartPolicy"] == "Never"
        names = {e["name"] for e in container["env"]}
        assert {kek_versions.BOOTSTRAP_POLICY_ENV, kek_versions.BOOTSTRAP_CODE_ENV, "PROCESS_ROLE"} <= names
