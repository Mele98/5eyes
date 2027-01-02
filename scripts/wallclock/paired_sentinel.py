#!/usr/bin/env python3
"""Gepaarter Foundation-Laufzeit-Sentinel (H-351 #1176, Methodenwechsel F17).

Ersetzt die feste Grenze ``elapsed_ms <= 15000`` des frueheren pytest-
Sentinels ``test_foundation_wallclock_budget_sentinel`` durch ZWEI
Bedingungen, die beide halten muessen (Codex-Vorgabe H-351):

1. Relativ: Basis (Merge-Base mit dem Zielbranch, eigener Worktree im selben
   Job) und Kopf werden abwechselnd mit identischem Messgeschirr
   (``foundation_probe.py``), identischem Foundation-Input, fester Thread-
   Pinning-Umgebung und fester Aufwaermung gemessen. Der Median der gepaarten
   Quotienten Kopf/Basis muss <= ``relative.max_median_ratio`` sein.
2. Absolut: der Median der Kopf-Messungen muss <= der unabhaengig
   kalibrierten Grenze der erkannten Runnerklasse sein
   (``runner_classes.json``, versioniert, Ratchet-Waechter in
   ``ares-backend/tests/test_paired_wallclock_sentinel.py``).

Nie gruen bei: fehlender Basismessung, unbekannter Runnerklasse,
abweichendem Ergebnis (Payload-Hash Basis != Kopf oder innerhalb eines
Baums nicht stabil), Zeitueberschreitung oder Fehlschlag einer Messung,
fachlich rotem Kopf-Verdikt. Kein Rerun, keine Ausnahme.
C-H357-07: jeder Payload-Hash ist vor dem Vergleich genau 64 Hexzeichen;
``null``, leer, Kurzform oder eine fehlende Messung (auch eine fehlende
Paarhaelfte) sind immer rot.
C-H357-08: die tatsaechliche Merge-Base wird je Lauf protokolliert und gegen
die freigegebene Basis (``base_policy``) gesichert; diese Datei schreibt nie
in runner_classes.json (keine automatische Nachkalibrierung).

Ausgabe: JSON-Beleg (``--out``), CI-Artefakt. Exit 0 nur bei PASS.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
CALIBRATION_FILE = SCRIPT_DIR / "runner_classes.json"
PROBE_SOURCE = SCRIPT_DIR / "foundation_probe.py"
PROBE_NAME = "_ares_wallclock_probe.py"  # beginnt nicht mit test_: nie in der Suite

# Feste Messumgebung (gleich fuer Basis und Kopf, unabhaengig vom Job-env).
PINNED_ENV = {
    "OMP_NUM_THREADS": "1",
    "OPENBLAS_NUM_THREADS": "1",
    "MKL_NUM_THREADS": "1",
    "OPENBLAS_CORETYPE": "Haswell",
    "PYTHONHASHSEED": "0",
}


# ---------------------------------------------------------------------------
# Runnerklasse
# ---------------------------------------------------------------------------

def detect_runner_class(cpuinfo_path: str = "/proc/cpuinfo") -> dict:
    model = None
    try:
        for line in Path(cpuinfo_path).read_text(encoding="utf-8", errors="replace").splitlines():
            if line.lower().startswith("model name"):
                model = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    if not model:
        model = platform.processor() or "unknown"
    nproc = os.cpu_count() or 0
    arch = platform.machine() or "unknown"
    return {
        "class_id": runner_class_id(platform.system(), arch, model, nproc),
        "system": platform.system(),
        "arch": arch,
        "cpu_model": model,
        "nproc": nproc,
    }


def runner_class_id(system: str, arch: str, model: str, nproc: int) -> str:
    return f"{system}/{arch}/{' '.join(model.split())}/{nproc}cpu"


def load_calibration(path: Path = CALIBRATION_FILE) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------
# Auswertung (rein, getestet)
# ---------------------------------------------------------------------------

@dataclass
class Measurement:
    tree: str  # "base" | "head"
    phase: str  # "warmup" | "pair"
    pair: int | None
    elapsed_ms: object  # A1208-01: Rohwert des Probe-JSON, geprueft in evaluate
    payload_sha256: str | None
    verdict_notes: list
    error: str | None = None
    verdict: str | None = None


def _timing_only(notes: list) -> bool:
    return all("elapsed_ms" in str(n) for n in notes)


def fachlich_rot(m: Measurement) -> bool:
    """Rot aus einem anderen Grund als der Laufzeit (die prueft dieser
    Sentinel selbst relativ/absolut). Gruen/gelb sind zulaessig wie im
    frueheren Sentinel; ein unbekanntes Verdikt zaehlt als rot."""
    if m.verdict not in {"green", "yellow", "red"}:
        return True
    return m.verdict == "red" and not _timing_only(m.verdict_notes)


def is_sha256_hex(value: object) -> bool:
    """C-H357-07: Payload-Hash = genau 64 Hexzeichen (kleingeschrieben, wie
    ``hashlib.sha256().hexdigest()``). ``None``, leer, Kurzform, Grossschrift
    oder Nicht-Text sind kein Hash."""
    return isinstance(value, str) and len(value) == 64 and all(ch in "0123456789abcdef" for ch in value)


def _is_commit_sha(value: object) -> bool:
    return isinstance(value, str) and len(value) == 40 and all(ch in "0123456789abcdef" for ch in value)


def _valid_elapsed(value: object) -> bool:
    """A1208-01: Laufzeit = echte, positive Ganzzahl in Millisekunden, so wie
    ``foundation_probe.py`` sie schreibt. Geprueft wird der ROHWERT des
    Probe-JSON, nie eine Umwandlung: ``bool`` (``true`` waere 1 ms), Text
    (``"6000"``), jede Gleitkommazahl (``6900.99`` wuerde abgeschnitten,
    ``NaN``/``inf`` sind keine Messung; auch ``6000.0`` ist nicht die
    vertraglich geschriebene Form) und Werte <= 0 sind defekt (rot)."""
    return type(value) is int and value > 0


def check_base(policy: dict | None, *, target: str, base_sha: str | None, target_sha: str | None,
               base_in_target: bool | None, anchor_is_ancestor: bool | None) -> dict:
    """C-H357-08: tatsaechliche Basis gegen die freigegebene Basis
    (``base_policy`` in runner_classes.json). Rein; die Git-Fakten liefert
    ``main``. Jede nicht belegte Bedingung ist rot."""
    failures: list[str] = []
    if not isinstance(policy, dict) or not policy.get("approved_target") \
            or not _is_commit_sha(policy.get("approved_anchor_sha")):
        failures.append("base_policy_missing: keine freigegebene Basis versioniert")
        policy = {}
    elif target != policy["approved_target"]:
        failures.append(f"base_target_not_approved: Ziel {target!r} != freigegeben {policy['approved_target']!r}")
    if base_sha is None:
        # A1208-03: ohne Basis ist die Basispruefung nie bestanden (der Beleg
        # zeigt sonst «Basispruefung: True» neben ``base_missing``).
        failures.append("base_missing: keine Basis (Merge-Base) bestimmt")
    else:
        if base_in_target is not True:
            failures.append(f"base_not_in_target: {base_sha} nicht im Zielstand {target_sha}")
        if anchor_is_ancestor is not True:
            failures.append(f"base_not_approved: freigegebener Ausgangsstand {policy.get('approved_anchor_sha')} "
                            f"ist kein Vorfahre der Basis {base_sha}")
    return {
        "ok": not failures,
        "failures": failures,
        "approved_target": policy.get("approved_target"),
        "approved_anchor_sha": policy.get("approved_anchor_sha"),
        "target": target,
        "target_sha": target_sha,
        "base_sha": base_sha,
        "base_in_target": base_in_target,
        "anchor_is_ancestor": anchor_is_ancestor,
    }


def schedule_failures(measurements: list[Measurement], *, pairs: int, warmup_per_tree: int) -> list[str]:
    """A1208-02: der Messbericht entspricht genau dem festen Ablauf
    (``run_schedule``): je Baum genau ``warmup_per_tree`` Aufwaermlaeufe und
    je Paar ``0..pairs-1`` genau eine Messung je Baum. Eine doppelte Messung
    wuerde sonst die vorige still ersetzen (eine langsame Messung
    verschwindet), ein Paar ausserhalb des Bereichs mitzaehlen und fehlende
    Aufwaermlaeufe unbemerkt bleiben. Jede Abweichung ist rot."""
    failures: list[str] = []
    seen: dict[tuple, int] = {}
    warmups = {"base": 0, "head": 0}
    for m in measurements:
        if m.tree not in warmups or m.phase not in ("warmup", "pair"):
            failures.append(f"measurement_unexpected: {m.tree}/{m.phase}/{m.pair}: unbekannter Baum oder Abschnitt")
            continue
        if m.phase == "warmup":
            if m.pair is not None:
                failures.append(f"measurement_unexpected: {m.tree}/warmup/{m.pair!r}: Aufwaermlauf mit Paarnummer")
            warmups[m.tree] += 1
            continue
        if type(m.pair) is not int or not 0 <= m.pair < pairs:
            failures.append(f"measurement_unexpected: {m.tree}/pair/{m.pair!r}: Paar ausserhalb 0..{pairs - 1}")
            continue
        key = (m.tree, m.pair)
        seen[key] = seen.get(key, 0) + 1
        if seen[key] == 2:
            failures.append(f"measurement_duplicate: {m.tree}/pair/{m.pair}: mehr als eine Messung")
    for tree, n in warmups.items():
        if n != warmup_per_tree:
            failures.append(f"measurement_unexpected: {tree}/warmup: {n} Aufwaermlaeufe statt {warmup_per_tree}")
    return failures


def evaluate(measurements: list[Measurement], calibration: dict, runner: dict, *, base_sha: str | None,
             base_check: dict | None = None) -> dict:
    """Entscheid PASS/FAIL. Jede Bedingung, die nicht belegt ist, ist FAIL."""
    rel = calibration["relative"]
    failures: list[str] = []
    cls = calibration["classes"].get(runner["class_id"])
    if base_sha is None:
        failures.append("base_missing: keine Basis (Merge-Base) bestimmt")
    if base_check is not None:
        failures.extend(base_check.get("failures") or ([] if base_check.get("ok") is True else ["base_check: rot"]))
    if cls is None:
        failures.append(f"unknown_runner_class: {runner['class_id']} nicht kalibriert")
    errors = [m for m in measurements if m.error]
    for m in errors:
        failures.append(f"measurement_error: {m.tree}/{m.phase}/{m.pair}: {m.error}")
    # C-H357-07: jede Messung ohne Fehler traegt einen echten Hash und eine
    # Laufzeit; sonst ist sie defekt (rot) und zaehlt nicht als Paarhaelfte.
    defect: set[int] = set()
    for idx, m in enumerate(measurements):
        if m.error:
            continue
        if not is_sha256_hex(m.payload_sha256):
            failures.append(f"hash_invalid: {m.tree}/{m.phase}/{m.pair}: {m.payload_sha256!r}")
            defect.add(idx)
        if not _valid_elapsed(m.elapsed_ms):
            failures.append(f"measurement_missing: {m.tree}/{m.phase}/{m.pair}: elapsed_ms {m.elapsed_ms!r}")
            defect.add(idx)
    valid = [m for idx, m in enumerate(measurements) if not m.error and idx not in defect]
    failures.extend(schedule_failures(measurements, pairs=int(rel["pairs"]),
                                      warmup_per_tree=int(rel["warmup_per_tree"])))

    pairs: dict[int, dict[str, Measurement]] = {}
    for m in valid:
        if m.phase == "pair":
            pairs.setdefault(m.pair, {})[m.tree] = m
    complete = sorted(i for i, p in pairs.items() if "base" in p and "head" in p)
    if len(complete) < int(rel["min_pairs"]):
        failures.append(f"too_few_pairs: {len(complete)} < {rel['min_pairs']}")
    expected_pairs = set(range(int(rel["pairs"])))
    for i in sorted(expected_pairs - set(complete)):
        failures.append(f"measurement_missing: Paar {i} unvollstaendig")
    if not any(m.tree == "base" and m.phase == "pair" for m in valid):
        failures.append("base_missing: keine gueltige Basismessung")
    if not any(m.tree == "head" and m.phase == "pair" for m in valid):
        failures.append("head_missing: keine gueltige Kopfmessung")

    hashes = {
        tree: sorted({m.payload_sha256 for m in valid if m.tree == tree})
        for tree in ("base", "head")
    }
    if len(hashes["base"]) > 1 or len(hashes["head"]) > 1:
        failures.append(f"result_unstable: Payload-Hash innerhalb eines Baums verschieden {hashes}")
    elif hashes["base"] and hashes["head"] and hashes["base"] != hashes["head"]:
        failures.append("result_mismatch: Payload-Hash Basis != Kopf (ungleiche Arbeit, kein Laufzeitvergleich)")

    for m in valid:
        if m.tree == "head" and fachlich_rot(m):
            failures.append(f"head_verdict_fachlich_rot: {m.verdict} {m.verdict_notes}")
            break

    ratios = [pairs[i]["head"].elapsed_ms / pairs[i]["base"].elapsed_ms for i in complete]
    head_ms = [pairs[i]["head"].elapsed_ms for i in complete]
    base_ms = [pairs[i]["base"].elapsed_ms for i in complete]
    median_ratio = statistics.median(ratios) if ratios else None
    median_head = statistics.median(head_ms) if head_ms else None
    if median_ratio is not None and median_ratio > float(rel["max_median_ratio"]):
        failures.append(f"relative: Median Quotient {median_ratio:.4f} > {rel['max_median_ratio']}")
    if cls is not None and median_head is not None and median_head > int(cls["abs_limit_ms"]):
        failures.append(f"absolute: Median Kopf {median_head} ms > {cls['abs_limit_ms']} ms ({runner['class_id']})")
    return {
        "status": "PASS" if not failures else "FAIL",
        "failures": failures,
        "ratios": [round(r, 4) for r in ratios],
        "median_ratio": None if median_ratio is None else round(median_ratio, 4),
        "max_median_ratio": float(rel["max_median_ratio"]),
        "head_ms": head_ms,
        "base_ms": base_ms,
        "median_head_ms": median_head,
        "median_base_ms": statistics.median(base_ms) if base_ms else None,
        "abs_limit_ms": None if cls is None else int(cls["abs_limit_ms"]),
        "payload_sha256": hashes,
        "base_check": base_check,
    }


def pair_order(i: int) -> tuple[str, str]:
    """Abwechselnd: gerade Paare Basis zuerst, ungerade Kopf zuerst."""
    return ("base", "head") if i % 2 == 0 else ("head", "base")


def run_schedule(probe: Callable[[str], dict], *, pairs: int, warmup: int) -> list[Measurement]:
    """Fester Ablauf: je ``warmup`` Aufwaermlaeufe (verworfen), dann ``pairs``
    abwechselnde Paare. ``probe(tree)`` liefert das Probe-JSON oder wirft."""
    out: list[Measurement] = []

    def one(tree: str, phase: str, pair: int | None) -> None:
        try:
            r = probe(tree)
            # A1208-01: Rohwert, keine Umwandlung -- ``evaluate`` prueft ihn
            # (``int(true)`` = 1 ms und ``int(6900.99)`` = 6900 waeren gruen).
            out.append(Measurement(tree, phase, pair, r.get("elapsed_ms"), r.get("payload_sha256"),
                                   list(r.get("verdict_notes") or []), verdict=r.get("verdict")))
        except Exception as exc:  # jede Abweichung wird ein Befund, nie still
            out.append(Measurement(tree, phase, pair, None, None, [], error=f"{type(exc).__name__}: {exc}"))

    for _ in range(warmup):
        one("base", "warmup", None)
        one("head", "warmup", None)
    for i in range(pairs):
        for tree in pair_order(i):
            one(tree, "pair", i)
    return out


# ---------------------------------------------------------------------------
# Git / Prozesse
# ---------------------------------------------------------------------------

def _git(*args: str, cwd: Path = REPO_ROOT) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def resolve_base(target: str, remote: str = "origin", cwd: Path = REPO_ROOT) -> tuple[str | None, str]:
    """Merge-Base von HEAD mit dem Zielbranch. Ist HEAD selbst der Zielstand
    (Push auf den Zielbranch), ist die Basis der erste Elternteil. Ohne
    Zielbranch oder Elternteil: None (= base_missing, rot)."""
    try:
        head = _git("rev-parse", "HEAD", cwd=cwd)
        base = _git("merge-base", "HEAD", f"{remote}/{target}", cwd=cwd)
        if base == head:
            return _git("rev-parse", "--verify", "HEAD^1", cwd=cwd), "first_parent_of_head"
        return base, f"merge-base HEAD {remote}/{target}"
    except (subprocess.CalledProcessError, FileNotFoundError) as exc:
        return None, f"error: {exc}"


def _is_ancestor(ancestor: str, descendant: str, cwd: Path = REPO_ROOT) -> bool | None:
    try:
        code = subprocess.run(["git", "merge-base", "--is-ancestor", ancestor, descendant], cwd=cwd,
                              capture_output=True, text=True).returncode
    except FileNotFoundError:
        return None
    return {0: True, 1: False}.get(code)  # andere Codes: nicht feststellbar (None = rot)


def git_base_facts(policy: dict | None, target: str, remote: str = "origin", base_sha: str | None = None,
                   cwd: Path = REPO_ROOT) -> dict:
    """C-H357-08: Git-Fakten fuer ``check_base`` (Zielstand, Basis im Ziel,
    freigegebener Ausgangsstand Vorfahre der Basis)."""
    try:
        target_sha = _git("rev-parse", "--verify", f"{remote}/{target}^{{commit}}", cwd=cwd)
    except (subprocess.CalledProcessError, FileNotFoundError):
        target_sha = None
    anchor = (policy or {}).get("approved_anchor_sha") if isinstance(policy, dict) else None
    return {
        "target_sha": target_sha,
        "base_in_target": None if not (base_sha and target_sha) else _is_ancestor(base_sha, target_sha, cwd),
        "anchor_is_ancestor": None if not (base_sha and anchor) else _is_ancestor(anchor, base_sha, cwd),
    }


def make_probe_runner(trees: dict[str, Path], python: str, timeout_s: int, workdir: Path) -> Callable[[str], dict]:
    counter = {"n": 0}
    # Die Messung laeuft mit cwd=<Baum>/ares-backend: alle Pfade absolut
    # (CI-Lauf 52603907569: relativer --workdir -> FileNotFoundError, rot).
    workdir = Path(workdir).resolve()

    def probe(tree: str) -> dict:
        counter["n"] += 1
        out = workdir / f"probe-{counter['n']:02d}-{tree}.json"
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
        env.update(PINNED_ENV)
        env["ARES_WALLCLOCK_PROBE_OUT"] = str(out)
        env.pop("DB_PATH", None)  # conftest legt eine Wegwerf-DB an, nie die Live-DB
        try:
            proc = subprocess.run(
                [python, "-m", "pytest", f"tests/{PROBE_NAME}", "-p", "no:xdist", "-p", "no:cacheprovider", "-q"],
                cwd=trees[tree] / "ares-backend", env=env, capture_output=True, text=True, timeout=timeout_s,
            )
        except subprocess.TimeoutExpired:
            raise TimeoutError(f"Messung > {timeout_s} s") from None
        (workdir / f"probe-{counter['n']:02d}-{tree}.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")
        if proc.returncode != 0 or not out.exists():
            raise RuntimeError(f"pytest exit {proc.returncode}: {(proc.stdout + proc.stderr)[-400:]}")
        return json.loads(out.read_text(encoding="utf-8"))

    return probe


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    # Zielbranch der Basis: ausdruecklicher Integrationszweig (versioniert im
    # Workflow, ARES_SENTINEL_TARGET) vor dem GitHub-Ziel des PR. Solange
    # Aenderungen ueber einen Integrationszweig laufen, ist develop nicht der
    # Stand, auf den der Kopf aufsetzt (CI-Lauf 52607676568: Basis develop
    # 1907049f, Kopf = Integrationsstand -> Payload-Hash verschieden, rot).
    ap.add_argument("--target", default=os.environ.get("ARES_SENTINEL_TARGET") or os.environ.get("GITHUB_BASE_REF") or "develop")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--out", required=True)
    ap.add_argument("--workdir", default=None)
    ap.add_argument("--python", default=sys.executable)
    ap.add_argument("--timeout-s", type=int, default=None)
    args = ap.parse_args(argv)

    calibration = load_calibration()
    rel = calibration["relative"]
    timeout_s = args.timeout_s or int(rel["per_measurement_timeout_s"])
    runner = detect_runner_class()
    workdir = Path(args.workdir or tempfile.mkdtemp(prefix="ares-paired-sentinel-")).resolve()
    workdir.mkdir(parents=True, exist_ok=True)
    base_sha, base_how = resolve_base(args.target, args.remote)
    head_sha = _git("rev-parse", "HEAD")
    base_check = check_base(calibration.get("base_policy"), target=args.target, base_sha=base_sha,
                            **git_base_facts(calibration.get("base_policy"), args.target, args.remote, base_sha))
    probe_bytes = PROBE_SOURCE.read_bytes()
    evidence = {
        "schema": "ares.paired_wallclock_sentinel.v1",
        "method": "paired base/head, median ratio + per-class absolute limit (H-351 #1176)",
        "head_sha": head_sha,
        "base_sha": base_sha,
        "base_resolution": base_how,
        "target": args.target,
        "target_sha": base_check["target_sha"],
        "base_check": base_check,
        "github_base_ref": os.environ.get("GITHUB_BASE_REF") or None,
        "runner": runner,
        "pinned_env": PINNED_ENV,
        "python": platform.python_version(),
        "probe_sha256": hashlib.sha256(probe_bytes).hexdigest(),
        "calibration_sha256": hashlib.sha256(CALIBRATION_FILE.read_bytes()).hexdigest(),
        "pairs": int(rel["pairs"]),
        "warmup_per_tree": int(rel["warmup_per_tree"]),
        "per_measurement_timeout_s": timeout_s,
    }
    measurements: list[Measurement] = []
    started = time.monotonic()
    known = runner["class_id"] in calibration["classes"]
    base_tree = workdir / "base-tree"
    placed: list[Path] = []
    try:
        if base_sha is not None and known:
            _git("worktree", "add", "--detach", str(base_tree), base_sha)
            trees = {"base": base_tree, "head": REPO_ROOT}
            for t in trees.values():
                dst = t / "ares-backend" / "tests" / PROBE_NAME
                dst.write_bytes(probe_bytes)  # byte-identisches Messgeschirr in beiden Baeumen
                placed.append(dst)
            measurements = run_schedule(
                make_probe_runner(trees, args.python, timeout_s, workdir),
                pairs=int(rel["pairs"]), warmup=int(rel["warmup_per_tree"]),
            )
    finally:
        for p in placed:
            p.unlink(missing_ok=True)
        if base_tree.exists():
            subprocess.run(["git", "worktree", "remove", "--force", str(base_tree)], cwd=REPO_ROOT, check=False)
            shutil.rmtree(base_tree, ignore_errors=True)
    result = evaluate(measurements, calibration, runner, base_sha=base_sha, base_check=base_check)
    evidence["duration_s"] = round(time.monotonic() - started, 1)
    evidence["measurements"] = [m.__dict__ for m in measurements]
    evidence["result"] = result
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(evidence, indent=2, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({k: result[k] for k in ("status", "failures", "ratios", "median_ratio", "median_head_ms", "abs_limit_ms")}, ensure_ascii=False))
    print(f"runner={runner['class_id']} base={base_sha} head={head_sha}")
    return 0 if result["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
