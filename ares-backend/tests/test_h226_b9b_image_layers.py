"""C-H280-P2-03: Das Inventar entsteht von aussen aus den Schichten des Images.

Die Archive baut der Test selbst (OCI-Layout, unkomprimiert oder gzip). Am echten
Server-Image laeuft derselbe Weg in ``container/ci_release_trust.sh``, samt einem
Image, dessen Startprogramm ein sauberes Inventar vortaeuscht.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
if str(REPO / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO / "scripts"))

import container_release as cr  # noqa: E402
from tests.test_h226_b9b_container_release import LINUX, _blocked, _statements  # noqa: E402

SITE = "opt/venv/lib/python3.12/site-packages"
BASE = "usr/local/lib/python3.12/site-packages"
OCI_TAR = "application/vnd.oci.image.layer.v1.tar"
DIR, LINK, HARD = object(), tarfile.SYMTYPE, tarfile.LNKTYPE


def _tar(rows: list[tuple[str, object]]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, content in rows:
            info = tarfile.TarInfo(name)
            if content is DIR:
                info.type = tarfile.DIRTYPE
            elif isinstance(content, tuple):
                info.type, info.linkname = content
            else:
                info.size = len(content)
            archive.addfile(info, io.BytesIO(content) if isinstance(content, bytes) else None)
    return buffer.getvalue()


def _package(name: str, version: str, site: str = SITE, body: bytes = b"x = 1\n") -> list[tuple[str, object]]:
    info, module = f"{name}-{version}.dist-info", f"{name.replace('-', '_')}.py"
    metadata = f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n\nName: nur Beschreibung\n".encode()
    digest = {key: base64.urlsafe_b64encode(hashlib.sha256(value).digest()).decode().rstrip("=")
              for key, value in {"body": body, "meta": metadata}.items()}
    record = (f"{module},sha256={digest['body']},{len(body)}\n{info}/METADATA,sha256={digest['meta']},{len(metadata)}\n"
              f"{info}/RECORD,,\n").encode()
    return [(f"{site}/{module}", body), (f"{site}/{info}/METADATA", metadata), (f"{site}/{info}/RECORD", record)]


def _locked() -> dict[str, str]:
    return cr.locked_python((REPO / cr.LOCKFILES[0]).read_text(encoding="utf-8"), LINUX)


def _clean() -> list[list[tuple[str, object]]]:
    """Zwei Schichten wie im Dockerfile: Basis-System, danach die Python-Umgebung."""
    status = ("Package: libc6\nStatus: install ok installed\nArchitecture: amd64\nVersion: 2.36-9\n"
              "Description: eins\n Version: gehoert zur Beschreibung\n\n"
              "Package: entfernt\nStatus: deinstall ok config-files\nArchitecture: amd64\nVersion: 1\n").encode()
    # K-16: Hinweisdatei mit den Lizenztexten liegt im Image und entspricht dem Quellstand.
    notices = (REPO / "ares-backend" / "THIRD_PARTY_NOTICES.md").read_bytes()
    system = [("./", DIR), ("bin", (LINK, "usr/bin")), ("var/lib/dpkg/status", status),
              (cr.NOTICES_IN_IMAGE, notices),
              ("usr/local/include/python3.12/patchlevel.h", b'#define PY_VERSION      \t"3.12.0"\n'),
              *_package("pip", "24", BASE)]
    python = [(SITE, DIR), ("opt/venv/pyvenv.cfg", b"home = /usr/local/bin\nversion = 3.12.0\n"),
              ("opt/venv/bin/python", (LINK, "/usr/local/bin/python3")), *_package("pip", "24")]
    for name, version in sorted(_locked().items()):
        python += _package(name, version)
    python.append((f"{SITE}/__pycache__/pip.cpython-312.pyc", b"erst beim Build erzeugt"))
    return [system, python]


def _archive(path: Path, layers: list, *, env=("PATH=/opt/venv/bin:/usr/bin",), packed=False, config=None,
             edit=None, media: str = OCI_TAR, index=None) -> Path:
    blobs: dict[str, bytes] = {}

    def add(data: bytes, media_type: str) -> dict:
        digest = hashlib.sha256(data).hexdigest()
        blobs[digest] = data
        return {"mediaType": media_type, "digest": "sha256:" + digest, "size": len(data)}

    tars = [layer if isinstance(layer, bytes) else _tar(layer) for layer in layers]
    image = {"architecture": "amd64", "os": "linux", "config": {"Env": list(env)},
             "rootfs": {"type": "layers", "diff_ids": ["sha256:" + hashlib.sha256(t).hexdigest() for t in tars]},
             **(config or {})}
    manifest = {"schemaVersion": 2, "config": add(json.dumps(image).encode(), "application/vnd.oci.image.config.v1+json"),
                "layers": [add(gzip.compress(t), media + "+gzip") if packed else add(t, media) for t in tars]}
    if edit:
        edit(manifest, blobs)
    top = add(json.dumps(manifest).encode(), "application/vnd.oci.image.manifest.v1+json")
    if index is not None:  # wie im containerd-Speicher von Docker: Index um das Manifest
        manifests = index({**top, "platform": {"architecture": "amd64", "os": "linux"}})
        top = add(json.dumps({"schemaVersion": 2, "manifests": manifests}).encode(),
                  "application/vnd.oci.image.index.v1+json")
    rows = [("index.json", json.dumps({"schemaVersion": 2, "manifests": [top]}).encode())]
    path.write_bytes(_tar(rows + [(f"blobs/sha256/{digest}", data) for digest, data in blobs.items()]))
    return path


@pytest.fixture()
def inventory(tmp_path):
    def build(*extra, layers=None, **kwargs) -> dict:
        return cr.collect_inventory(_archive(tmp_path / "image.tar", [*(layers or _clean()), *extra], **kwargs))

    return build


def _differs(result: dict) -> None:
    _blocked("RELEASE_IMAGE_DIFFERS_FROM_LOCK", lambda: _statements(digest=result["image_digest"], inventory=result))


# --- Positivkontrolle ---------------------------------------------------------

@pytest.mark.parametrize("packed", [False, True])
def test_inventory_is_read_from_the_layers(inventory, packed):
    result = inventory(packed=packed)
    assert dict(map(tuple, result["venv"])) == {**_locked(), "pip": "24"}
    assert (result["base"], result["deb"]) == ([["pip", "24"]], [["libc6", "2.36-9", "amd64"]])
    assert result["environment"] == LINUX and result["undeclared_files"] == []
    assert result["native_license_gaps"] == [] and result["native_license_open"] == []
    provenance = _statements(digest=result["image_digest"], inventory=result)[1]["predicate"]
    internal = provenance["buildDefinition"]["internalParameters"]
    assert internal["inventorySha256"] == cr._sha256(cr.canonical_json(result))


ATTACHMENT = {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": "sha256:" + "d" * 64, "size": 1,
              "platform": {"architecture": "unknown", "os": "unknown"}}


def test_index_with_one_image_and_builder_attachments(inventory):
    """Fund aus dem CI-Lauf: Docker legt um das Manifest einen Index. Massgeblich
    ist dessen Digest, denn darauf zeigt das Deployment."""
    direct, indexed = inventory(), inventory(index=lambda image: [image, ATTACHMENT])
    assert {**indexed, "image_digest": direct["image_digest"]} == direct
    assert indexed["image_digest"] != direct["image_digest"]


@pytest.mark.parametrize("index", [
    lambda image: [image, {**image, "platform": {"architecture": "arm64", "os": "linux"}}],
    lambda image: [image, {key: value for key, value in ATTACHMENT.items() if key != "platform"}],
    lambda image: [image, {**ATTACHMENT, "platform": {"architecture": "unknown", "os": "linux"}}],
    lambda image: [ATTACHMENT],
    lambda image: [{**image, "size": 1}],
    lambda image: [{**image, "digest": "sha256:" + "e" * 64}],
], ids=["zwei-plattformen", "ohne-plattform", "halb-unbekannt", "nur-beilage", "groesse", "fehlt"])
def test_index_must_name_exactly_one_image(inventory, index):
    _blocked("RELEASE_INVENTORY_FAILED", lambda: inventory(index=index))


def test_inventory_of_another_image_gets_no_statement(inventory):
    _blocked("RELEASE_SUBJECT_MISMATCH", lambda: _statements(digest="sha256:" + "b" * 64, inventory=inventory()))


# --- Das Image bescheinigt sich nicht selbst ------------------------------------

def test_no_code_from_the_image_is_executed(inventory, monkeypatch):
    """Ein ausgetauschtes Python aendert das Ergebnis nicht, denn es laeuft nie."""
    def forbidden(*_args, **_kwargs):
        raise AssertionError("Das Inventar darf keinen Prozess starten.")

    monkeypatch.setattr(subprocess, "Popen", forbidden)
    clean = inventory()
    liar = inventory([("opt/venv/bin/python", b"#!/bin/echo sauberes Inventar\n")])
    assert {**liar, "image_digest": clean["image_digest"]} == clean
    assert liar["image_digest"] != clean["image_digest"]


@pytest.mark.parametrize("layer", [
    _package("implant", "6.6.6"),                                           # zusaetzliches Paket
    [(f"{SITE}/implant.py", b"import os\n")],                                 # Datei ohne Paket
    [(f"{SITE}/implant.pyc", b"ohne Quelltext")],
    [(f"{SITE}/implant.py", (LINK, "/opt/anderswo/implant.py"))],
    [(f"{SITE}/pip.py", b"ausgetauscht\n")],                                  # Inhalt weicht vom Paket ab
    [(f"{SITE}/.wh.pip.py", b"")],                                            # Datei fehlt
    _package("Pip", "99"),                                                    # dasselbe Paket zweimal
], ids=["paket", "modul", "bytecode", "verweis", "inhalt", "geloescht", "doppelt"])
def test_content_outside_the_lock_is_found(inventory, layer):
    _differs(inventory(layer))


# --- Schichtregeln ---------------------------------------------------------------

def test_later_layers_replace_and_remove(inventory):
    name, version = next(iter(sorted(_locked().items())))
    old = f"{SITE}/{name}-{version}.dist-info"
    parent, _, leaf = old.rpartition("/")
    removed = inventory([(f"{parent}/.wh.{leaf}", b"")])
    assert name not in dict(map(tuple, removed["venv"]))
    assert removed["undeclared_files"] == [f"{SITE}/{name.replace('-', '_')}.py"]  # Verzeichnis ganz weg
    changed = inventory([(f"{parent}/.wh.{leaf}", b""), *_package(name, "0.0.1")])
    assert dict(map(tuple, changed["venv"]))[name] == "0.0.1"
    # Verdeckte Schichten zaehlen nicht, der neue Inhalt schon, unabhaengig von der Reihenfolge.
    opaque = [*_package("pip", "24"), (f"{SITE}/.wh..wh..opq", b"")]
    assert inventory(opaque)["venv"] == [["pip", "24"]]


def test_hard_links_carry_the_content_of_their_target(inventory):
    row = _package("implant", "6.6.6")
    linked = [("opt/venv/share/METADATA", row[1][1]), (row[1][0], (HARD, "opt/venv/share/METADATA")), row[0], row[2]]
    assert ["implant", "6.6.6"] in inventory(linked)["venv"]


@pytest.mark.parametrize("layer", [
    [("bin/implant", b"")],                                                   # durch einen Verweis hindurch
    [("../etc/passwd", b"")],
    [("opt/.wh..wh.plnk", b"")],
    [(f"{SITE}/x", (HARD, "fehlt"))],
    [(f"{SITE}/x", (HARD, SITE))],
    _tar([("a", b"")]) + _tar([(f"{SITE}/implant.py", b"verdeckt")]),         # zweites Archiv hinter dem Ende
    [(f"{SITE}/implant-1.egg/EGG-INFO/PKG-INFO", b""), (f"{SITE}/implant-1.egg", DIR)],
    [(f"{SITE}/implant-1.dist-info", (LINK, "/opt/anderswo"))],
    [(f"{SITE}/pip-24.dist-info", (LINK, "/opt/anderswo"))],                  # ersetzt ein Verzeichnis
    [(f"{SITE}/implant-1.dist-info/METADATA", b"Name: implant\n\n"), (f"{SITE}/implant-1.dist-info/RECORD", b"")],
    [("opt/venv/lib/python3.11/site-packages", DIR)],
    [("opt/venv/pyvenv.cfg", b"version = 3.11.9\n")],
    [("var/lib/dpkg/.wh.status", b"")],
], ids=["verweis", "ausserhalb", "marke", "hartlink", "hartlink-verzeichnis", "anhang", "egg",
        "metadatenverweis", "verzeichnis-ersetzt", "ohne-version", "zwei-umgebungen", "version", "dpkg"])
def test_ambiguous_layers_block(inventory, layer):
    _blocked("RELEASE_INVENTORY_FAILED", lambda: inventory(layer))


# --- Bindung an den Digest -----------------------------------------------------------

def _swap_layer(manifest, blobs):
    blobs[manifest["layers"][2]["digest"][7:]] = _tar([("a", b"")])


def _other_layer(manifest, blobs):
    data = _tar([("a", b"")])
    blobs[hashlib.sha256(data).hexdigest()] = data
    manifest["layers"][2] = {"mediaType": OCI_TAR, "digest": "sha256:" + hashlib.sha256(data).hexdigest(),
                             "size": len(data)}


def _swap_config(manifest, blobs):
    key = manifest["config"]["digest"][7:]
    blobs[key] = blobs[key].replace(b"amd64", b"arm64")


@pytest.mark.parametrize("edit", [
    _swap_config,
    _swap_layer,                                                  # Inhalt passt nicht zum Digest
    _other_layer,                                                 # Digest stimmt, Konfiguration nennt andere Schicht
    lambda manifest, _blobs: manifest["layers"].pop(),
    lambda manifest, _blobs: manifest["layers"][0].update(size=1),
    lambda manifest, _blobs: manifest.pop("layers"),              # Index statt Image
    lambda manifest, blobs: blobs.pop(manifest["config"]["digest"][7:]),
])
def test_every_part_is_bound_to_the_digest(inventory, edit):
    harmless = [("etc/hostname", b"x")]  # die dritte Schicht: ohne sie waere das Inventar vollstaendig
    assert inventory(harmless)["undeclared_files"] == []
    _blocked("RELEASE_INVENTORY_FAILED", lambda: inventory(harmless, edit=edit))


@pytest.mark.parametrize("change", [
    {"media": "application/vnd.oci.image.layer.v1.tar+zstd"},
    {"env": ["PATH=/opt/venv/bin", "PYTHONPATH=/opt/anderswo"]},
    {"env": ["PATH=/opt/venv/bin", "LD_PRELOAD=/opt/anderswo.so"]},
    {"env": ["PATH=/usr/local/bin:/opt/venv/bin"]},
    {"config": {"architecture": "riscv64"}},
    {"config": {"os": "windows"}},
])
def test_unsupported_or_redirected_runtime_blocks(inventory, change):
    _blocked("RELEASE_INVENTORY_FAILED", lambda: inventory(**change))


def test_command_line_takes_an_archive_never_an_image_name(tmp_path, capsys):
    options = {o for a in next(a for a in cr._parser()._actions if a.dest == "command").choices["inventory"]._actions
               for o in a.option_strings}
    assert options == {"-h", "--help", "--oci-archive", "--out"}
    archive = _archive(tmp_path / "image.tar", _clean())
    assert cr.main(["inventory", "--oci-archive", str(archive), "--out", str(tmp_path / "inventory.json")]) == 0
    assert json.loads(capsys.readouterr().out)["image_digest"] == cr.oci_archive_digest(archive)
