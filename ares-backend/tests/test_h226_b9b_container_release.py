"""H-226 B9 (AC-26, AC-61, AC-62, AC-64): Herkunft und Freigabe des Server-Images.

* Stueckliste und Provenienz entstehen nur, wenn das gebaute Image genau der
  hashgebundenen Lock-Datei entspricht;
* das Institut prueft gegen seine eigene Freigabedatei: fremde, veraenderte,
  widerrufene, zu alte, gesperrte oder nicht freigegebene Releases sperren mit
  stabilem Reason-Code;
* das Deployment muss per Digest auf genau das gepruefte Image zeigen.

Die Signatur im HSM belegt ``test_h226_b9b_release_signing_hsm_live.py``.
"""
from __future__ import annotations

import base64
import copy
import io
import json
import re
import sys
import tarfile
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

import container_release as cr  # noqa: E402

DIGEST = "sha256:" + "a" * 64
OTHER = "sha256:" + "b" * 64
SOURCE = "git+https://source.example.invalid/ares"
BUILDER = "https://builder.example.invalid/workflow@refs/heads/main"


class SoftSigner:
    """Nur im Test: das Werkzeug selbst kennt keinen Weg mit Schluesseldatei."""

    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.pem = self.key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
        self.key_id = cr.load_public_key(self.pem)[1]

    def sign(self, message: bytes) -> bytes:
        return self.key.sign(message, ec.ECDSA(hashes.SHA256()))


LINUX = {"os_name": "posix", "sys_platform": "linux", "platform_machine": "x86_64", "platform_system": "Linux",
         "platform_python_implementation": "CPython", "implementation_name": "cpython", "python_version": "3.12",
         "python_full_version": "3.12.0", "implementation_version": "3.12.0", "platform_release": "",
         "platform_version": "", "extra": ""}


def _inventory(digest: str = DIGEST) -> dict:
    lock = cr.locked_python((REPO / cr.LOCKFILES[0]).read_text(encoding="utf-8"), LINUX)
    return {"format": cr.INVENTORY_FORMAT, "image_digest": digest, "environment": LINUX,
            "python_version": "3.12.0", "undeclared_files": [],
            "native_license_gaps": [], "native_license_open": [],
            "venv": [[n, v] for n, v in sorted(lock.items())] + [["pip", "1.0"]], "base": [["pip", "1.0"]],
            "deb": [["libc6", "2.36-9+deb12u1", "amd64"]]}


def _statements(digest: str = DIGEST, sequence: int = 7, **over) -> list[dict]:
    args = dict(digest=digest, inventory=_inventory(digest), version="1.2.3", sequence=sequence, source_uri=SOURCE,
                commit="c" * 40, builder_id=BUILDER, invocation_id="run-1", created="2026-12-10T00:00:00Z")
    return cr.build_statements(**{**args, **over})


@pytest.fixture(scope="module")
def signer() -> SoftSigner:
    return SoftSigner()


@pytest.fixture(scope="module")
def bundle(signer) -> dict:
    return cr.sign_statements(_statements(), signer, signer.pem)


def _policy(signer, **over) -> dict:
    return {"format": cr.POLICY_FORMAT,
            "signing_keys": [{"key_id": signer.key_id, "public_key_pem": signer.pem, "status": "active"}],
            "allowed_builders": [BUILDER], "allowed_sources": [SOURCE], "minimum_release_sequence": 7,
            "approved_digests": [DIGEST], "blocked_digests": [], **over}


def _verify(bundle, policy, digest: str = DIGEST, stage: str = "rollout") -> dict:
    return cr.verify_release(json.dumps(bundle).encode(), json.dumps(policy).encode(), image_digest=digest, stage=stage)


def _blocked(code: str, call) -> None:
    with pytest.raises(cr.ReleaseBlocked) as caught:
        call()
    assert caught.value.code == code, str(caught.value)


# --- Positivkontrolle -------------------------------------------------------

def test_signed_release_with_sbom_and_provenance_is_accepted(signer, bundle):
    result = _verify(bundle, _policy(signer))
    assert result["status"] == "verified" and result["release_sequence"] == 7 and result["commit"] == "c" * 40
    assert result["components"] > 50
    # Aufnahme ohne Freigabe ist moeglich, Rollout nicht.
    assert _verify(bundle, _policy(signer, approved_digests=[]), stage="intake")["status"] == "verified"


def test_statements_describe_image_source_and_base_images():
    sbom, provenance = (s["predicate"] for s in _statements())
    groups = {c["group"] for c in sbom["components"]}
    assert {"python", "python-base", "debian", "runtime", "reporting"} <= groups
    deps = provenance["buildDefinition"]["resolvedDependencies"]
    assert deps[0] == {"uri": SOURCE, "digest": {"gitCommit": "c" * 40}}
    assert sum(d["uri"].startswith("docker://") for d in deps) == 2
    assert {d["uri"] for d in deps if d["uri"].startswith("file:")} == {f"file:{p}" for p in cr.LOCKFILES}


# --- AC-26/AC-64: Herkunft --------------------------------------------------

@pytest.mark.parametrize("change", ["extra", "missing", "version", "undeclared", "unchecked", "empty"])
def test_image_that_differs_from_the_lock_gets_no_statement(change):
    inventory = _inventory()
    if change == "extra":
        inventory["venv"].append(["implant", "6.6.6"])
    elif change == "missing":
        inventory["venv"].pop(0)
    elif change == "version":
        inventory["venv"][0][1] = "0.0.1"
    elif change == "undeclared":
        inventory["undeclared_files"] = ["opt/venv/lib/python3.12/site-packages/implant.py"]
    elif change == "unchecked":
        del inventory["undeclared_files"]
    else:
        inventory["deb"] = []
    code = "RELEASE_INVENTORY_FAILED" if change == "empty" else "RELEASE_IMAGE_DIFFERS_FROM_LOCK"
    _blocked(code, lambda: _statements(inventory=inventory))


def test_platform_markers_follow_the_image_not_the_checking_machine():
    """Fund aus dem CI-Lauf am echten Image: ``colorama`` ist nur fuer Windows gesperrt."""
    lock = (REPO / cr.LOCKFILES[0]).read_text(encoding="utf-8")
    linux, windows = cr.locked_python(lock, LINUX), cr.locked_python(lock, {**LINUX, "sys_platform": "win32"})
    assert "colorama" not in linux and "uvloop" in linux
    assert "colorama" in windows and "uvloop" not in windows
    inventory = _inventory()
    inventory["venv"].append(["colorama", windows["colorama"]])
    _blocked("RELEASE_IMAGE_DIFFERS_FROM_LOCK", lambda: _statements(inventory=inventory))


def _tamper_payload(bundle: dict, index: int, edit) -> dict:
    out = copy.deepcopy(bundle)
    statement = json.loads(base64.b64decode(out["attestations"][index]["payload"]))
    edit(statement)
    out["attestations"][index]["payload"] = base64.b64encode(cr.canonical_json(statement)).decode()
    return out


def test_manipulated_attestation_is_rejected(signer, bundle):
    policy = _policy(signer)
    removed = _tamper_payload(bundle, 0, lambda s: s["predicate"]["components"].pop())
    _blocked("RELEASE_SIGNATURE_INVALID", lambda: _verify(removed, policy))
    retyped = copy.deepcopy(bundle)
    retyped["attestations"][0]["payloadType"] = "text/plain"
    _blocked("RELEASE_ATTESTATION_INVALID", lambda: _verify(retyped, policy))


def test_dsse_encoding_matches_the_specification_example():
    """Ohne festen Wert wuerden Signieren und Pruefen gemeinsam abweichen koennen."""
    assert cr.pae("http://example.com/HelloWorld", b"hello world") ==         b"DSSEv1 29 http://example.com/HelloWorld 11 hello world"


def test_signature_covers_the_exact_image(signer, bundle):
    policy = _policy(signer, approved_digests=[DIGEST, OTHER])
    _blocked("RELEASE_SUBJECT_MISMATCH", lambda: _verify({**bundle, "image_digest": OTHER}, policy, digest=OTHER))


@pytest.mark.parametrize("keep", [[], [0], [1]])
def test_both_attestations_are_mandatory(signer, bundle, keep):
    partial = {**bundle, "attestations": [bundle["attestations"][i] for i in keep]}
    _blocked("RELEASE_ATTESTATION_MISSING", lambda: _verify(partial, _policy(signer)))


def test_sbom_of_another_build_is_rejected(signer, bundle):
    inventory = _inventory()
    inventory["deb"].append(["libfoo", "1", "amd64"])
    foreign = cr.sign_statements(_statements(inventory=inventory), signer, signer.pem)
    mixed = {**bundle, "attestations": [foreign["attestations"][0], bundle["attestations"][1]]}
    _blocked("RELEASE_ATTESTATION_INVALID", lambda: _verify(mixed, _policy(signer)))


@pytest.mark.parametrize("field", ["allowed_builders", "allowed_sources"])
def test_unapproved_builder_or_source_is_rejected(signer, bundle, field):
    policy = _policy(signer, **{field: ["https://somewhere-else.example.invalid"]})
    _blocked("RELEASE_PROVENANCE_REJECTED", lambda: _verify(bundle, policy))


def _with_sbom(signer, edit) -> dict:
    """Echt signiertes, in sich stimmiges Buendel mit veraenderter Stueckliste."""
    statements = _statements()
    edit(statements[0]["predicate"])
    statements[1]["predicate"]["buildDefinition"]["internalParameters"]["sbomSha256"] = cr._sha256(
        cr.canonical_json(statements[0]["predicate"]))
    return cr.sign_statements(statements, signer, signer.pem)


@pytest.mark.parametrize("edit", [
    lambda s: s.update(bomFormat="nicht-CycloneDX"),
    lambda s: s.update(version="keine-Zahl"),
    lambda s: s.pop("specVersion"),
    lambda s: s.update(unbekannt=1),
    lambda s: s["components"][0].pop("name"),
    lambda s: s["components"][0].update(type="sonstiges"),
    lambda s: s["components"][0].update(licenses=[{"license": {"id": "Keine-SPDX-Kennung"}}]),
    lambda s: s["components"].append(dict(s["components"][0])),
], ids=["format", "version", "fassung", "feld", "name", "typ", "spdx", "doppelt"])
def test_signed_but_invalid_cyclonedx_is_rejected(signer, edit):
    """C-H280-P2-02: eine gueltige Signatur macht aus beliebigem JSON keine Stueckliste."""
    policy = _policy(signer)
    assert _verify(_with_sbom(signer, lambda s: None), policy)["status"] == "verified"
    _blocked("RELEASE_ATTESTATION_INVALID", lambda: _verify(_with_sbom(signer, edit), policy))


@pytest.mark.parametrize("name", sorted(cr.SBOM_SCHEMAS))
@pytest.mark.parametrize("fault", ["weakened", "missing"])
def test_changed_or_missing_schema_verifies_nothing(signer, bundle, tmp_path, monkeypatch, name, fault):
    for source in cr.SBOM_SCHEMAS:
        (tmp_path / source).write_bytes((cr.SBOM_SCHEMA_DIR / source).read_bytes())
    monkeypatch.setattr(cr, "SBOM_SCHEMA_DIR", tmp_path)
    assert _verify(bundle, _policy(signer))["status"] == "verified"
    if fault == "weakened":
        (tmp_path / name).write_text("{}", encoding="utf-8")
    else:
        (tmp_path / name).unlink()
    _blocked("RELEASE_VERIFIER_INCOMPLETE", lambda: _verify(bundle, _policy(signer)))


def test_tool_environment_is_hash_bound_and_audited():
    """Hersteller, Institut und CI benutzen dieselbe Lock-Datei; gemeinsame Pakete
    haben dieselbe Fassung wie im Produkt."""
    def pins(name):
        return dict(re.findall(r"^([a-z0-9-]+)==([^\s\\;]+)", (REPO / "ares-backend" / name).read_text("utf-8"), re.M))

    tool = pins("requirements-release-tool.lock")
    assert pins("requirements-release-tool.txt").items() <= tool.items()
    assert pins("requirements-hsm.txt").items() <= tool.items() and "jsonschema" in tool
    product = {**pins("requirements-server.lock"), **pins("requirements-release.lock")}
    assert {n: v for n, v in tool.items() if product.get(n, v) != v} == {}
    assert pins("requirements-dev.txt")["jsonschema"] == tool["jsonschema"]
    workflows = REPO / ".github" / "workflows"
    assert "pip-audit -r ares-backend/requirements-release-tool.lock --require-hashes --disable-pip" in (
        workflows / "dependency_audit.yml").read_text("utf-8")
    assert "pip install -q --require-hashes --no-deps -r ares-backend/requirements-release-tool.lock" in (
        workflows / "container_build.yml").read_text("utf-8")


# --- AC-61: Schluesselidentitaet und Widerruf -------------------------------

def test_foreign_key_is_rejected_even_under_a_known_key_id(signer):
    foreign = SoftSigner()
    forged = cr.sign_statements(_statements(), foreign, foreign.pem)
    _blocked("RELEASE_SIGNATURE_INVALID", lambda: _verify(forged, _policy(signer)))
    for row in forged["attestations"]:
        row["signatures"][0]["keyid"] = signer.key_id
    _blocked("RELEASE_SIGNATURE_INVALID", lambda: _verify(forged, _policy(signer)))


def test_revoked_key_invalidates_every_release_it_signed(signer, bundle):
    fresh = SoftSigner()
    keys = [{"key_id": signer.key_id, "public_key_pem": signer.pem, "status": "revoked"},
            {"key_id": fresh.key_id, "public_key_pem": fresh.pem, "status": "active"}]
    _blocked("RELEASE_SIGNING_KEY_REVOKED", lambda: _verify(bundle, _policy(signer, signing_keys=keys)))
    # Positivkontrolle: mit dem neuen Schluessel signiert ist dasselbe Image zulaessig.
    again = cr.sign_statements(_statements(), fresh, fresh.pem)
    assert _verify(again, _policy(signer, signing_keys=keys))["status"] == "verified"


def test_signer_that_does_not_match_the_published_identity_yields_no_bundle(signer):
    _blocked("RELEASE_SIGNER_IDENTITY_MISMATCH",
             lambda: cr.sign_statements(_statements(), SoftSigner(), signer.pem))


def test_there_is_no_command_line_path_with_a_key_file():
    sign = next(a for a in cr._parser()._actions if a.dest == "command").choices["sign"]
    options = {o for action in sign._actions for o in action.option_strings}
    assert {"--pkcs11-library", "--token-serial", "--public-key"} <= options
    assert not [o for o in options if "private" in o or o in ("--key", "--key-file", "--pin")]


def test_replaced_pkcs11_library_is_never_loaded(tmp_path):
    library = tmp_path / "hsm.so"
    library.write_bytes(b"replaced")
    _blocked("RELEASE_SIGNER_IDENTITY_MISMATCH",
             lambda: cr.Pkcs11Signer(str(library), "0" * 64, "token", "serial", "key", "pin"))
    _blocked("RELEASE_SIGNER_UNAVAILABLE",
             lambda: cr.Pkcs11Signer(str(library), "0" * 64, "token", "serial", "key", ""))


# --- AC-62: Rollback-Sperre und Freigabe ------------------------------------

def test_older_release_is_blocked_by_the_minimum(signer, bundle):
    policy = _policy(signer, minimum_release_sequence=8)
    for stage in ("intake", "rollout"):
        _blocked("RELEASE_ROLLBACK_BLOCKED", lambda: _verify(bundle, policy, stage=stage))


def test_release_number_is_signed_not_claimed(signer, bundle):
    def bump(statement):
        statement["predicate"]["buildDefinition"]["internalParameters"]["releaseSequence"] = 99

    _blocked("RELEASE_SIGNATURE_INVALID",
             lambda: _verify(_tamper_payload(bundle, 1, bump), _policy(signer, minimum_release_sequence=8)))


def test_blocked_and_unapproved_digests_do_not_roll_out(signer, bundle):
    _blocked("RELEASE_NOT_APPROVED", lambda: _verify(bundle, _policy(signer, approved_digests=[OTHER])))
    _blocked("RELEASE_BLOCKED", lambda: _verify(bundle, _policy(signer, blocked_digests=[DIGEST])))


POLICY_FAULTS = {
    "Feld fehlt": lambda p: p.pop("minimum_release_sequence"),
    "Tippfehler": lambda p: p.update(blocked_digest=[]),
    "Mindest-Release null": lambda p: p.update(minimum_release_sequence=0),
    "Mindest-Release Wahrheitswert": lambda p: p.update(minimum_release_sequence=True),
    "keine Builder": lambda p: p.update(allowed_builders=[]),
    "kurzer Digest": lambda p: p.update(blocked_digests=["sha256:abc"]),
    "keine Schluessel": lambda p: p.update(signing_keys=[]),
    "fremde Kennung": lambda p: p["signing_keys"][0].update(key_id="0" * 64),
    "unbekannter Status": lambda p: p["signing_keys"][0].update(status="Revoked"),
}


@pytest.mark.parametrize("fault", sorted(POLICY_FAULTS))
def test_incomplete_policy_blocks_instead_of_weakening(signer, bundle, fault):
    policy = copy.deepcopy(_policy(signer))
    POLICY_FAULTS[fault](policy)
    _blocked("RELEASE_POLICY_INVALID", lambda: _verify(bundle, policy))


def test_duplicate_json_keys_are_rejected(signer, bundle):
    raw = json.dumps(_policy(signer)).encode()
    doubled = raw[:-1] + b', "minimum_release_sequence": 1}'
    _blocked("RELEASE_POLICY_INVALID", lambda: cr.verify_release(
        json.dumps(bundle).encode(), doubled, image_digest=DIGEST, stage="rollout"))


# --- Deployment und Kommandozeile -------------------------------------------

def test_every_container_must_point_to_the_verified_digest():
    template = (REPO / "docs" / "bank" / "deployment-beispiel.yaml").read_text(encoding="utf-8")
    template = template.replace("${ARES_IMAGE}", "registry.example.invalid/ares-server")
    rendered = template.replace("${ARES_IMAGE_DIGEST}", DIGEST)
    assert cr.verify_deployment(rendered, DIGEST) == 3  # Migrator, Web, Worker
    _blocked("RELEASE_DEPLOYMENT_MISMATCH",
             lambda: cr.verify_deployment(template.replace("${ARES_IMAGE_DIGEST}", DIGEST, 2)
                                          .replace("${ARES_IMAGE_DIGEST}", OTHER), DIGEST))
    _blocked("RELEASE_DEPLOYMENT_MISMATCH",
             lambda: cr.verify_deployment(rendered.replace("@" + DIGEST, ":latest", 1), DIGEST))
    _blocked("RELEASE_DEPLOYMENT_MISMATCH", lambda: cr.verify_deployment("kind: ConfigMap", DIGEST))


def _oci(path: Path, digest: str, blob: bytes) -> Path:
    with tarfile.open(path, "w") as archive:
        for name, data in (("index.json", json.dumps({"manifests": [{"digest": digest}]}).encode()),
                           (f"blobs/sha256/{digest[7:]}", blob)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def test_archive_digest_is_recomputed(tmp_path):
    blob = b'{"schemaVersion": 2}'
    good = "sha256:" + cr._sha256(blob)
    assert cr.oci_archive_digest(_oci(tmp_path / "ok.tar", good, blob)) == good
    _blocked("RELEASE_DIGEST_INVALID", lambda: cr.oci_archive_digest(_oci(tmp_path / "bad.tar", DIGEST, blob)))


def test_command_line_reports_and_exits_fail_closed(tmp_path, signer, bundle, capsys):
    (tmp_path / "bundle.json").write_text(json.dumps(bundle), encoding="utf-8")
    argv = ["verify", "--image-digest", DIGEST, "--bundle", str(tmp_path / "bundle.json"),
            "--policy", str(tmp_path / "policy.json"), "--stage", "rollout"]
    assert cr.main(argv) == 2
    assert json.loads(capsys.readouterr().out)["reason_code"] == "RELEASE_POLICY_MISSING"
    (tmp_path / "policy.json").write_text(json.dumps(_policy(signer)), encoding="utf-8")
    assert cr.main(argv) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "verified"
