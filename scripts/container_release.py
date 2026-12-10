#!/usr/bin/env python3
"""H-226 B9 (AC-26, AC-61, AC-62, AC-64): Herkunft und Freigabe des Server-Images.

Hersteller (Release):
  inventory  -- liest aus dem GEBAUTEN Image, was wirklich darin liegt
                (Python-Pakete beider Umgebungen, Debian-Pakete);
  statements -- erzeugt daraus die Stueckliste (CycloneDX 1.5) und die
                Build-Provenienz (SLSA v1), beide als in-toto-Statement an den
                Image-Digest gebunden. Weicht das Image von der hashgebundenen
                Lock-Datei ab, entsteht nichts;
  sign       -- signiert beide Statements (DSSE, ECDSA P-256/SHA-256). Der private
                Schluessel liegt im HSM (PKCS#11, nicht exportierbar). Einen Weg
                mit Schluesseldatei gibt es bewusst nicht.

Institut (vor jedem Rollout):
  verify     -- prueft das Release-Buendel gegen die EIGENE Freigabedatei des
                Instituts (veroeffentlichte Schluesselidentitaeten, Widerruf,
                Mindest-Release, freigegebene Digests) und optional das
                gerenderte Deployment. Fehlt etwas, ist das Ergebnis immer eine
                Sperre mit Reason-Code (Exit 2).

Das Werkzeug laeuft ausserhalb des zu pruefenden Images: ein Image darf seine
eigene Echtheit nie selbst bescheinigen. Kein Netzwerkzugriff.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
BUNDLE_FORMAT = "ares-container-release/1"
POLICY_FORMAT = "ares-release-policy/1"
INVENTORY_FORMAT = "ares-image-inventory/1"
PAYLOAD_TYPE = "application/vnd.in-toto+json"
STATEMENT_TYPE = "https://in-toto.io/Statement/v1"
SBOM_PREDICATE = "https://cyclonedx.org/bom"
PROVENANCE_PREDICATE = "https://slsa.dev/provenance/v1"
BUILD_TYPE = "urn:ares:build:container:1"
IMAGE_NAME = "ares-server"
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
COMMIT = re.compile(r"[0-9a-f]{40}")
# ``python -m venv`` legt pip an; es steht nicht in der Lock-Datei.
VENV_BOOTSTRAP = frozenset({"pip"})

LOCKFILES = (
    "ares-backend/requirements-server.lock",
    "ares-desktop/frontend/reporting/package-lock.json",
    "ares-backend/container/Dockerfile",
)


class ReleaseBlocked(Exception):
    """Sperre mit stabilem Reason-Code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


# ---------------------------------------------------------------------------
# Hilfen
# ---------------------------------------------------------------------------

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical_json(data: object) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def strict_json(raw: bytes, code: str, what: str):
    """JSON ohne doppelte Schluessel -- sonst saehen zwei Leser zwei Inhalte."""
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError(f"doppelter Schluessel {key!r}")
            out[key] = value
        return out

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ReleaseBlocked(code, f"{what} ist kein eindeutiges JSON.") from exc


def _read(path: Path, code: str, what: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError as exc:
        raise ReleaseBlocked(code, f"{what} ist nicht lesbar.") from exc


def _b64(text: object, code: str) -> bytes:
    if not isinstance(text, str):
        raise ReleaseBlocked(code, "Base64-Feld fehlt.")
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ReleaseBlocked(code, "Base64-Feld ist ungueltig.") from exc


def require_digest(value: object) -> str:
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ReleaseBlocked("RELEASE_DIGEST_INVALID", "Image-Digest muss sha256:<64 hex> sein.")
    return value


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


# ---------------------------------------------------------------------------
# Hersteller: Inventar, Stueckliste, Provenienz
# ---------------------------------------------------------------------------

# Laeuft IM Image (dort gibt es keine Shell, nur den Interpreter).
INVENTORY_CODE = r'''
import importlib.metadata as m, json, os, platform, sys, sysconfig
def dists(path):
    return sorted({(d.metadata["Name"], d.version) for d in m.distributions(path=[path])})
venv = sysconfig.get_paths()["purelib"]
base = "/usr/local/lib/python%d.%d/site-packages" % tuple(map(int, platform.python_version_tuple()[:2]))
deb, row = [], {}
with open("/var/lib/dpkg/status", encoding="utf-8") as fh:
    for line in list(fh) + ["\n"]:
        if line == "\n":
            if row.get("Status", "").endswith(" installed"):
                deb.append((row["Package"], row["Version"], row["Architecture"]))
            row = {}
        elif line[0] not in " \t":
            key, _, value = line.partition(":")
            row[key] = value.strip()
environment = {"os_name": os.name, "sys_platform": sys.platform, "platform_machine": platform.machine(),
               "platform_python_implementation": platform.python_implementation(), "platform_release": "",
               "platform_system": platform.system(), "platform_version": "", "extra": "",
               "python_version": ".".join(platform.python_version_tuple()[:2]),
               "python_full_version": platform.python_version(), "implementation_name": sys.implementation.name,
               "implementation_version": platform.python_version()}
print(json.dumps({"format": "ares-image-inventory/1", "environment": environment, "python_version": platform.python_version(),
                  "venv": dists(venv), "base": dists(base), "deb": sorted(deb)}))
'''


def collect_inventory(image: str) -> dict:
    result = subprocess.run(
        ["docker", "run", "--rm", "--network", "none", "--read-only", "--tmpfs", "/tmp", image, "-c", INVENTORY_CODE],
        capture_output=True, text=True, check=False)
    if result.returncode != 0:
        raise ReleaseBlocked("RELEASE_INVENTORY_FAILED", "Das Image liess sich nicht inventarisieren.")
    return strict_json(result.stdout.encode("utf-8"), "RELEASE_INVENTORY_FAILED", "Inventar")


def _canonical_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def locked_python(lock_text: str, environment: dict[str, str]) -> dict[str, str]:
    """Pakete der Lock-Datei, deren Plattformbedingung in ``environment`` (Umgebung
    des gebauten Images, nicht des pruefenden Rechners) gilt."""
    from packaging.markers import Marker

    found = re.findall(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s\\;]+)(?:[ \t]*;([^\\\n]+))?",
                       lock_text, re.MULTILINE)
    return {_canonical_name(name): version for name, version, marker in found
            if not marker.strip() or Marker(marker.strip()).evaluate(environment)}


def check_inventory(inventory: dict, lock_text: str) -> None:
    """Das Image enthaelt genau die gesperrten Python-Pakete -- nicht mehr, nicht weniger."""
    if inventory.get("format") != INVENTORY_FORMAT or not inventory.get("deb") \
            or not inventory.get("venv") or not inventory.get("environment"):
        raise ReleaseBlocked("RELEASE_INVENTORY_FAILED", "Inventar ist unvollstaendig.")
    locked = locked_python(lock_text, inventory["environment"])
    actual = {_canonical_name(name): version for name, version in inventory["venv"]}
    extra = {n for n in actual if n not in locked} - VENV_BOOTSTRAP
    missing = {n for n in locked if n not in actual}
    changed = {n for n in locked if n in actual and locked[n] != actual[n]}
    if not locked or extra or missing or changed:
        raise ReleaseBlocked("RELEASE_IMAGE_DIFFERS_FROM_LOCK",
                             f"zusaetzlich {sorted(extra)}, fehlend {sorted(missing)}, andere Version {sorted(changed)}")


def npm_components(lockfile: Path) -> list[dict]:
    """In die Reporting-Oberflaeche gebuendelte Pakete (ohne Entwicklungswerkzeuge)."""
    lock = json.loads(lockfile.read_text(encoding="utf-8"))
    out = []
    for key, meta in sorted((lock.get("packages") or {}).items()):
        if "node_modules/" not in key or meta.get("dev") or not meta.get("version"):
            continue
        name = key.rsplit("node_modules/", 1)[1]
        out.append({"type": "library", "group": "reporting", "name": name, "version": meta["version"],
                    "purl": f"pkg:npm/{name.replace('@', '%40')}@{meta['version']}"})
    return out


def build_sbom(inventory: dict, *, version: str, created: str, repo: Path = REPO_ROOT) -> dict:
    components = []
    for group, rows in (("python", inventory["venv"]), ("python-base", inventory["base"])):
        for name, ver in rows:
            components.append({"type": "library", "group": group, "name": name, "version": ver,
                               "purl": f"pkg:pypi/{_canonical_name(name)}@{ver}"})
    for name, ver, arch in inventory["deb"]:
        components.append({"type": "library", "group": "debian", "name": name, "version": ver,
                           "purl": f"pkg:deb/debian/{name}@{ver.replace('+', '%2B').replace(':', '%3A')}?arch={arch}"})
    components.append({"type": "platform", "group": "runtime", "name": "cpython",
                       "version": inventory["python_version"]})
    components += npm_components(repo / "ares-desktop" / "frontend" / "reporting" / "package-lock.json")
    return {"bomFormat": "CycloneDX", "specVersion": "1.5", "version": 1,
            "metadata": {"timestamp": created,
                         "component": {"type": "container", "name": IMAGE_NAME, "version": version}},
            "components": components}


def base_images(dockerfile: str) -> list[dict]:
    rows = re.findall(r"^ARG \w+_IMAGE=(\S+)@(sha256:[0-9a-f]{64})$", dockerfile, re.MULTILINE)
    if not rows:
        raise ReleaseBlocked("RELEASE_BASE_IMAGE_UNPINNED", "Dockerfile ohne per Digest gepinnte Basis-Images.")
    return [{"uri": f"docker://{name}", "digest": {"sha256": digest[7:]}} for name, digest in rows]


def _statement(digest: str, predicate_type: str, predicate: dict) -> dict:
    return {"_type": STATEMENT_TYPE,
            "subject": [{"name": IMAGE_NAME, "digest": {"sha256": require_digest(digest)[7:]}}],
            "predicateType": predicate_type, "predicate": predicate}


def build_statements(*, digest: str, inventory: dict, version: str, sequence: int, source_uri: str, commit: str,
                     builder_id: str, invocation_id: str, created: str, repo: Path = REPO_ROOT) -> list[dict]:
    if not _positive_int(sequence):
        raise ReleaseBlocked("RELEASE_SEQUENCE_INVALID", "Release-Nummer muss eine ganze Zahl >= 1 sein.")
    if not COMMIT.fullmatch(commit):
        raise ReleaseBlocked("RELEASE_SOURCE_INVALID", "Commit muss 40 Hex-Zeichen haben.")
    if not all(str(v or "").strip() for v in (version, source_uri, builder_id, invocation_id, created)):
        raise ReleaseBlocked("RELEASE_SOURCE_INVALID", "Version, Quelle, Builder, Lauf und Zeitpunkt sind Pflicht.")
    check_inventory(inventory, (repo / LOCKFILES[0]).read_text(encoding="utf-8"))
    sbom = build_sbom(inventory, version=version, created=created, repo=repo)
    dependencies = [{"uri": source_uri, "digest": {"gitCommit": commit}}]
    dependencies += base_images((repo / LOCKFILES[2]).read_text(encoding="utf-8"))
    # Zeilenenden vereinheitlicht: derselbe Commit ergibt ueberall denselben Hash.
    dependencies += [{"uri": f"file:{rel}",
                      "digest": {"sha256": _sha256((repo / rel).read_bytes().replace(b"\r\n", b"\n"))}}
                     for rel in LOCKFILES]
    provenance = {
        "buildDefinition": {
            "buildType": BUILD_TYPE,
            "externalParameters": {"source": source_uri, "commit": commit, "dockerfile": LOCKFILES[2]},
            "internalParameters": {"releaseVersion": version, "releaseSequence": sequence,
                                   "sbomSha256": _sha256(canonical_json(sbom))},
            "resolvedDependencies": dependencies,
        },
        "runDetails": {"builder": {"id": builder_id},
                       "metadata": {"invocationId": invocation_id, "finishedOn": created}},
    }
    return [_statement(digest, SBOM_PREDICATE, sbom), _statement(digest, PROVENANCE_PREDICATE, provenance)]


def oci_archive_digest(path: Path) -> str:
    """Manifest-Digest eines OCI-Archivs; der Inhalt muss zum Digest passen."""
    try:
        with tarfile.open(path) as archive:
            index = json.loads(archive.extractfile("index.json").read())
            manifests = index.get("manifests") or []
            if len(manifests) != 1:
                raise ReleaseBlocked("RELEASE_DIGEST_INVALID", "Das Archiv muss genau ein Image enthalten.")
            digest = require_digest(manifests[0].get("digest"))
            blob = archive.extractfile(f"blobs/sha256/{digest[7:]}").read()
    except (OSError, KeyError, ValueError, AttributeError, tarfile.TarError) as exc:
        raise ReleaseBlocked("RELEASE_DIGEST_INVALID", "Das Archiv ist kein lesbares OCI-Image.") from exc
    if _sha256(blob) != digest[7:]:
        raise ReleaseBlocked("RELEASE_DIGEST_INVALID", "Manifest und Digest im Archiv passen nicht zusammen.")
    return digest


# ---------------------------------------------------------------------------
# Signatur (DSSE, ECDSA P-256)
# ---------------------------------------------------------------------------

def pae(payload_type: str, payload: bytes) -> bytes:
    """DSSE Pre-Authentication Encoding: Typ und Inhalt sind beide signiert."""
    kind = payload_type.encode("utf-8")
    return b"DSSEv1 %d %b %d %b" % (len(kind), kind, len(payload), payload)


def load_public_key(pem: object):
    """Liefert (Schluessel, key_id); key_id = SHA-256 des SubjectPublicKeyInfo."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        key = serialization.load_pem_public_key(str(pem).encode("utf-8"))
    except Exception as exc:  # noqa: BLE001 -- jede Ursache sperrt gleich
        raise ReleaseBlocked("RELEASE_POLICY_INVALID", "Oeffentlicher Schluessel ist nicht lesbar.") from exc
    if not isinstance(key, ec.EllipticCurvePublicKey) or not isinstance(key.curve, ec.SECP256R1):
        raise ReleaseBlocked("RELEASE_POLICY_INVALID", "Zugelassen ist nur ECDSA mit P-256.")
    der = key.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return key, _sha256(der)


def signature_valid(public_key, signature: bytes, message: bytes) -> bool:
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec

    try:
        public_key.verify(signature, message, ec.ECDSA(hashes.SHA256()))
    except (InvalidSignature, ValueError):
        return False
    return True


class Pkcs11Signer:
    """Signiert im HSM. Zugelassen ist nur ein nicht exportierbarer P-256-Schluessel
    auf dem Token mit der erwarteten Seriennummer."""

    def __init__(self, library: str, library_sha256: str, token_label: str, token_serial: str, key_label: str,
                 pin: str) -> None:
        if not all(str(v or "").strip() for v in (library, library_sha256, token_label, token_serial, key_label, pin)):
            raise ReleaseBlocked("RELEASE_SIGNER_UNAVAILABLE", "HSM-Angaben sind unvollstaendig.")
        # Vor dem Laden: eine ausgetauschte Bibliothek fuehrt hier nie Code aus.
        raw = _read(Path(library), "RELEASE_SIGNER_UNAVAILABLE", "PKCS#11-Bibliothek")
        if _sha256(raw) != library_sha256.strip().lower():
            raise ReleaseBlocked("RELEASE_SIGNER_IDENTITY_MISMATCH", "PKCS#11-Bibliothek ist nicht die freigegebene.")
        try:
            import pkcs11
        except ImportError as exc:
            raise ReleaseBlocked("RELEASE_SIGNER_UNAVAILABLE", "python-pkcs11 ist nicht installiert.") from exc
        self._p11, self._library, self._pin = pkcs11, library, pin
        self._token_label, self._token_serial, self._key_label = token_label, token_serial.strip(), key_label

    def sign(self, message: bytes) -> bytes:
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

        p11 = self._p11
        try:
            token = p11.lib(self._library).get_token(token_label=self._token_label)
            serial = token.serial
            serial = serial.decode("ascii", "replace") if isinstance(serial, bytes) else str(serial)
            if serial.strip().strip("\x00") != self._token_serial:
                raise ReleaseBlocked("RELEASE_SIGNER_IDENTITY_MISMATCH", "Token traegt eine andere Seriennummer.")
            with token.open(user_pin=self._pin) as session:
                key = session.get_key(object_class=p11.ObjectClass.PRIVATE_KEY, key_type=p11.KeyType.EC,
                                      label=self._key_label)
                if not key[p11.Attribute.SENSITIVE] or key[p11.Attribute.EXTRACTABLE]:
                    raise ReleaseBlocked("RELEASE_SIGNING_KEY_EXPORTABLE",
                                         "Der Signierschluessel ist exportierbar oder nicht sensitiv.")
                raw = key.sign(hashlib.sha256(message).digest(), mechanism=p11.Mechanism.ECDSA)
        except ReleaseBlocked:
            raise
        except Exception as exc:  # noqa: BLE001 -- nie PIN oder Pfad in der Meldung
            raise ReleaseBlocked("RELEASE_SIGNER_UNAVAILABLE",
                                 f"HSM-Signatur fehlgeschlagen ({type(exc).__name__}).") from exc
        half = len(raw) // 2
        return encode_dss_signature(int.from_bytes(raw[:half], "big"), int.from_bytes(raw[half:], "big"))


def sign_statements(statements: list[dict], signer, public_key_pem: str) -> dict:
    """``signer.sign(bytes) -> DER``. Jede Signatur wird sofort gegen die
    veroeffentlichte Identitaet geprueft; ein falscher HSM-Schluessel liefert nie
    ein Buendel."""
    public_key, key_id = load_public_key(public_key_pem)
    digests = {s["subject"][0]["digest"]["sha256"] for s in statements}
    if len(digests) != 1:
        raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Statements gelten fuer verschiedene Images.")
    attestations = []
    for statement in statements:
        payload = canonical_json(statement)
        message = pae(PAYLOAD_TYPE, payload)
        signature = signer.sign(message)
        if not signature_valid(public_key, signature, message):
            raise ReleaseBlocked("RELEASE_SIGNER_IDENTITY_MISMATCH",
                                 "Der HSM-Schluessel gehoert nicht zur veroeffentlichten Identitaet.")
        attestations.append({"payloadType": PAYLOAD_TYPE, "payload": base64.b64encode(payload).decode("ascii"),
                             "signatures": [{"keyid": key_id, "sig": base64.b64encode(signature).decode("ascii")}]})
    return {"format": BUNDLE_FORMAT, "image_digest": "sha256:" + digests.pop(), "attestations": attestations}


# ---------------------------------------------------------------------------
# Institut: Pruefung vor dem Rollout
# ---------------------------------------------------------------------------

_POLICY_FIELDS = frozenset({"format", "signing_keys", "allowed_builders", "allowed_sources",
                            "minimum_release_sequence", "approved_digests", "blocked_digests"})


def load_policy(raw: bytes) -> dict:
    """Freigabedatei des Instituts. Jedes Feld ist Pflicht; unbekannte Felder
    sperren (ein Tippfehler darf nie still eine Regel abschalten)."""
    policy = strict_json(raw, "RELEASE_POLICY_INVALID", "Freigabedatei")
    if not isinstance(policy, dict) or policy.get("format") != POLICY_FORMAT or set(policy) != _POLICY_FIELDS:
        raise ReleaseBlocked("RELEASE_POLICY_INVALID", "Freigabedatei: Format oder Felder stimmen nicht.")
    for name in ("allowed_builders", "allowed_sources", "approved_digests", "blocked_digests", "signing_keys"):
        if not isinstance(policy[name], list):
            raise ReleaseBlocked("RELEASE_POLICY_INVALID", f"{name} muss eine Liste sein.")
    for name in ("allowed_builders", "allowed_sources"):
        if not policy[name] or not all(isinstance(v, str) and v.strip() for v in policy[name]):
            raise ReleaseBlocked("RELEASE_POLICY_INVALID", f"{name} darf nicht leer sein.")
    for value in policy["approved_digests"] + policy["blocked_digests"]:
        if not isinstance(value, str) or not DIGEST.fullmatch(value):
            raise ReleaseBlocked("RELEASE_POLICY_INVALID", "Digest-Liste enthaelt keinen vollen sha256-Digest.")
    if not _positive_int(policy["minimum_release_sequence"]):
        raise ReleaseBlocked("RELEASE_POLICY_INVALID", "minimum_release_sequence muss eine ganze Zahl >= 1 sein.")
    keys: dict[str, tuple[object, str]] = {}
    for row in policy["signing_keys"]:
        if not isinstance(row, dict) or set(row) != {"key_id", "public_key_pem", "status"}:
            raise ReleaseBlocked("RELEASE_POLICY_INVALID", "signing_keys: key_id, public_key_pem, status sind Pflicht.")
        key, key_id = load_public_key(row["public_key_pem"])
        if row["key_id"] != key_id or key_id in keys or row["status"] not in ("active", "revoked"):
            raise ReleaseBlocked("RELEASE_POLICY_INVALID", "signing_keys: Kennung, Dublette oder Status ungueltig.")
        keys[key_id] = (key, row["status"])
    if not any(status == "active" for _key, status in keys.values()):
        raise ReleaseBlocked("RELEASE_POLICY_INVALID", "Kein aktiver Signierschluessel freigegeben.")
    return {**policy, "keys": keys}


def _verified_statement(envelope: object, policy: dict) -> dict:
    if not isinstance(envelope, dict) or set(envelope) != {"payloadType", "payload", "signatures"} \
            or envelope["payloadType"] != PAYLOAD_TYPE or not isinstance(envelope["signatures"], list):
        raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Attestierung hat nicht das erwartete Format.")
    payload = _b64(envelope["payload"], "RELEASE_ATTESTATION_INVALID")
    message = pae(PAYLOAD_TYPE, payload)
    valid = revoked = False
    for row in envelope["signatures"]:
        key_id = row.get("keyid") if isinstance(row, dict) else None
        known = policy["keys"].get(key_id) if isinstance(key_id, str) else None
        if known is None:
            continue
        public_key, status = known
        if status == "revoked":
            # Widerruf gilt rueckwirkend: mit einem entwendeten Schluessel laesst
            # sich jedes Datum signieren, ein Zeitpunkt im Statement beweist nichts.
            revoked = True
        elif signature_valid(public_key, _b64(row.get("sig"), "RELEASE_ATTESTATION_INVALID"), message):
            valid = True
    if not valid:
        if revoked:
            raise ReleaseBlocked("RELEASE_SIGNING_KEY_REVOKED", "Signiert mit einem widerrufenen Schluessel.")
        raise ReleaseBlocked("RELEASE_SIGNATURE_INVALID", "Keine gueltige Signatur eines freigegebenen Schluessels.")
    statement = strict_json(payload, "RELEASE_ATTESTATION_INVALID", "Statement")
    if not isinstance(statement, dict) or statement.get("_type") != STATEMENT_TYPE:
        raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Kein in-toto-Statement.")
    return statement


def _field(data: object, *path: str):
    for key in path:
        if not isinstance(data, dict) or key not in data:
            raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", f"Feld {'.'.join(path)} fehlt.")
        data = data[key]
    return data


def verify_release(bundle_raw: bytes, policy_raw: bytes, *, image_digest: str, stage: str) -> dict:
    """``stage="intake"``: Echtheit fuer die Freigabeentscheidung des Instituts.
    ``stage="rollout"``: zusaetzlich muss das Institut genau diesen Digest
    freigegeben haben."""
    if stage not in ("intake", "rollout"):
        raise ReleaseBlocked("RELEASE_POLICY_INVALID", "Unbekannte Pruefstufe.")
    digest = require_digest(image_digest)
    policy = load_policy(policy_raw)
    if digest in policy["blocked_digests"]:
        raise ReleaseBlocked("RELEASE_BLOCKED", "Dieses Image hat das Institut gesperrt.")
    bundle = strict_json(bundle_raw, "RELEASE_ATTESTATION_INVALID", "Release-Buendel")
    if not isinstance(bundle, dict) or set(bundle) != {"format", "image_digest", "attestations"} \
            or bundle["format"] != BUNDLE_FORMAT or not isinstance(bundle["attestations"], list):
        raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Release-Buendel hat nicht das erwartete Format.")
    predicates: dict[str, dict] = {}
    for envelope in bundle["attestations"]:
        statement = _verified_statement(envelope, policy)
        # Massgeblich ist der signierte Digest, nicht das Feld im Buendel.
        if statement.get("subject") != [{"name": IMAGE_NAME, "digest": {"sha256": digest[7:]}}]:
            raise ReleaseBlocked("RELEASE_SUBJECT_MISMATCH", "Die Signatur gilt fuer ein anderes Image.")
        kind = statement.get("predicateType")
        if kind not in (SBOM_PREDICATE, PROVENANCE_PREDICATE) or kind in predicates:
            raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Unbekannte oder doppelte Attestierung.")
        predicates[kind] = _field(statement, "predicate")
    if set(predicates) != {SBOM_PREDICATE, PROVENANCE_PREDICATE}:
        raise ReleaseBlocked("RELEASE_ATTESTATION_MISSING", "Stueckliste und Provenienz sind beide Pflicht.")
    sbom, provenance = predicates[SBOM_PREDICATE], predicates[PROVENANCE_PREDICATE]
    internal = _field(provenance, "buildDefinition", "internalParameters")
    if _field(internal, "sbomSha256") != _sha256(canonical_json(sbom)) or not _field(sbom, "components"):
        raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Stueckliste gehoert nicht zu diesem Build.")
    if _field(provenance, "buildDefinition", "buildType") != BUILD_TYPE:
        raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Unbekannte Bauart.")
    source = _field(provenance, "buildDefinition", "externalParameters", "source")
    commit = _field(provenance, "buildDefinition", "externalParameters", "commit")
    builder = _field(provenance, "runDetails", "builder", "id")
    if builder not in policy["allowed_builders"] or source not in policy["allowed_sources"]:
        raise ReleaseBlocked("RELEASE_PROVENANCE_REJECTED", "Builder oder Quelle ist nicht freigegeben.")
    sequence = _field(internal, "releaseSequence")
    if not _positive_int(sequence):
        raise ReleaseBlocked("RELEASE_ATTESTATION_INVALID", "Release-Nummer fehlt.")
    if sequence < policy["minimum_release_sequence"]:
        raise ReleaseBlocked("RELEASE_ROLLBACK_BLOCKED", f"Release {sequence} liegt unter dem Mindest-Release "
                                                         f"{policy['minimum_release_sequence']}.")
    if stage == "rollout" and digest not in policy["approved_digests"]:
        raise ReleaseBlocked("RELEASE_NOT_APPROVED", "Das Institut hat diesen Digest nicht freigegeben.")
    return {"status": "verified", "stage": stage, "image_digest": digest, "source": source, "commit": commit,
            "builder": builder, "release_version": _field(internal, "releaseVersion"), "release_sequence": sequence,
            "components": len(sbom["components"])}


def verify_deployment(text: str, image_digest: str) -> int:
    """Jeder Container im gerenderten Deployment zeigt auf genau diesen Digest."""
    import yaml

    digest = require_digest(image_digest)
    images: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("containers", "initContainers", "ephemeralContainers"):
                    for row in value if isinstance(value, list) else [value]:
                        images.append(str(row.get("image") or "") if isinstance(row, dict) else "")
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    try:
        for document in yaml.safe_load_all(text):
            walk(document)
    except yaml.YAMLError as exc:
        raise ReleaseBlocked("RELEASE_DEPLOYMENT_MISMATCH", "Deployment ist kein lesbares YAML.") from exc
    if not images or any(not image.endswith("@" + digest) for image in images):
        raise ReleaseBlocked("RELEASE_DEPLOYMENT_MISMATCH",
                             "Mindestens ein Container zeigt nicht per Digest auf das gepruefte Image.")
    return len(images)


# ---------------------------------------------------------------------------
# Kommandozeile
# ---------------------------------------------------------------------------

def _write(path: Path, data: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8") + b"\n")


def _digest_from(args) -> str:
    return oci_archive_digest(args.oci_archive) if args.oci_archive else require_digest(args.image_digest)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    def with_digest(cmd):
        group = cmd.add_mutually_exclusive_group(required=True)
        group.add_argument("--image-digest")
        group.add_argument("--oci-archive", type=Path)

    cmd = sub.add_parser("inventory")
    cmd.add_argument("--image", required=True)
    cmd.add_argument("--out", type=Path, required=True)
    cmd = sub.add_parser("statements")
    with_digest(cmd)
    cmd.add_argument("--inventory", type=Path, required=True)
    cmd.add_argument("--release-version", required=True)
    cmd.add_argument("--release-sequence", type=int, required=True)
    for name in ("--source-uri", "--commit", "--builder-id", "--invocation-id", "--created"):
        cmd.add_argument(name, required=True)
    cmd.add_argument("--out", type=Path, required=True)
    cmd = sub.add_parser("sign")
    cmd.add_argument("--statements", type=Path, required=True)
    cmd.add_argument("--public-key", type=Path, required=True)
    for name in ("--pkcs11-library", "--pkcs11-library-sha256", "--token-label", "--token-serial", "--key-label"):
        cmd.add_argument(name, required=True)
    cmd.add_argument("--pin-env", default="ARES_RELEASE_HSM_PIN", help="Name der Umgebungsvariable mit der PIN")
    cmd.add_argument("--out", type=Path, required=True)
    cmd = sub.add_parser("verify")
    with_digest(cmd)
    cmd.add_argument("--bundle", type=Path, required=True)
    cmd.add_argument("--policy", type=Path, required=True)
    cmd.add_argument("--stage", choices=("intake", "rollout"), required=True)
    cmd.add_argument("--deployment", type=Path, action="append", default=[])
    return parser


def run(args) -> dict:
    if args.command == "inventory":
        _write(args.out, collect_inventory(args.image))
        return {"status": "inventory"}
    if args.command == "statements":
        inventory = strict_json(_read(args.inventory, "RELEASE_INVENTORY_FAILED", "Inventar"),
                                "RELEASE_INVENTORY_FAILED", "Inventar")
        digest = _digest_from(args)
        _write(args.out, build_statements(
            digest=digest, inventory=inventory, version=args.release_version, sequence=args.release_sequence,
            source_uri=args.source_uri, commit=args.commit, builder_id=args.builder_id,
            invocation_id=args.invocation_id, created=args.created))
        return {"status": "statements", "image_digest": digest}
    if args.command == "sign":
        statements = strict_json(_read(args.statements, "RELEASE_ATTESTATION_INVALID", "Statements"),
                                 "RELEASE_ATTESTATION_INVALID", "Statements")
        signer = Pkcs11Signer(args.pkcs11_library, args.pkcs11_library_sha256, args.token_label, args.token_serial,
                              args.key_label, os.environ.get(args.pin_env, ""))
        pem = _read(args.public_key, "RELEASE_SIGNER_UNAVAILABLE", "Oeffentlicher Schluessel").decode("utf-8", "replace")
        bundle = sign_statements(statements, signer, pem)
        _write(args.out, bundle)
        return {"status": "signed", "image_digest": bundle["image_digest"],
                "key_id": bundle["attestations"][0]["signatures"][0]["keyid"]}
    digest = _digest_from(args)
    result = verify_release(_read(args.bundle, "RELEASE_ATTESTATION_MISSING", "Release-Buendel"),
                            _read(args.policy, "RELEASE_POLICY_MISSING", "Freigabedatei des Instituts"),
                            image_digest=digest, stage=args.stage)
    result["deployment_containers"] = sum(
        verify_deployment(_read(p, "RELEASE_DEPLOYMENT_MISMATCH", "Deployment").decode("utf-8", "replace"), digest)
        for p in args.deployment)
    return result


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        result = run(args)
    except ReleaseBlocked as exc:
        print(json.dumps({"status": "blocked", "reason_code": exc.code, "detail": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
