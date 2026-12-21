#!/usr/bin/env python3
"""H-217 C-G1-05: fail-closed Gate fuer Abhaengigkeits-Schwachstellen (npm).

Liest den JSON-Bericht von ``npm audit --json`` (vollstaendig, inkl. Build-/Dev-
Abhaengigkeiten), das Lockfile des Verzeichnisses (``package-lock.json``) und die
versionierten Ausnahmen in ``.github/dependency-exceptions.json``.

Rot (Exit 1), wenn
- der Bericht fehlt, nicht parsbar ist oder einen Scanner-/Registryfehler meldet;
- ein Fund mit Schweregrad ``high``/``critical`` ohne gueltige Ausnahme besteht;
- eine verwendete Ausnahme abgelaufen ist oder Pflichtangaben fehlen.

H-291 (Codex §3.3): Eine Ausnahme ist an das geprueft Installierte gebunden,
nicht an eine Frist allein. Sie deckt nur, wenn
- die betroffenen Installationsorte und deren Lockfile-Versionen exakt
  ``installed`` entsprechen (andere/zusaetzliche Kopie oder Version -> rot);
- jede vom Bericht fuer das Paket gemeldete Advisory-Kennung in ``advisories``
  steht (neue Meldung -> rot, auch wenn das Paket ausgenommen ist);
- ``owner`` eine Rolle ist (keine E-Mail-Adresse) und ``reviewed`` ein gueltiges
  Pruefdatum vor ``expires`` und nicht in der Zukunft ist;
- der gemeldete Schweregrad des Pakets nicht ueber dem geprueften ``severity``
  liegt (Codex H-297b F8: high -> critical bei gleichen Kennungen ist rot).
Alte Felder bleiben lesbar; eine Ausnahme im alten Format ist unvollstaendig und
damit rot. Nicht mehr benoetigte Ausnahmen oder Kennungen werden gemeldet
(Aufraeumen), aber nicht rot.
Nur Standardbibliothek; keine Netzwerkzugriffe.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

BLOCKING = ("high", "critical")
REQUIRED = ("directory", "package", "reason", "exposure", "compensation", "owner", "reviewed", "expires",
            "upgrade_path")
BOUND = ("installed", "advisories", "severity")
SEVERITY_RANK = {"info": 0, "low": 1, "moderate": 2, "high": 3, "critical": 4}
ADVISORY_ID = re.compile(r"(GHSA(?:-[0-9a-z]{4}){3}|CVE-\d{4}-\d{4,})")


def _advisory_ids(item: dict) -> tuple[set[str], list[str]]:
    """Kennungen der direkt gemeldeten Advisories; nicht identifizierbare als Fehlerliste."""
    ids: set[str] = set()
    unknown: list[str] = []
    for via in item.get("via") or []:
        if not isinstance(via, dict):
            continue  # Verweis auf ein anderes Paket; wird dort selbst bewertet
        match = ADVISORY_ID.search(str(via.get("url") or ""))
        if match:
            ids.add(match.group(1))
        else:
            unknown.append(str(via.get("source") or via.get("title") or "?"))
    return ids, unknown


def _check_binding(name: str, item: dict, entry: dict, lockfile: dict | None, today: dt.date) -> list[str]:
    problems: list[str] = []
    installed = entry.get("installed")
    advisories = entry.get("advisories")
    if not isinstance(installed, dict) or not installed or not all(
            isinstance(k, str) and isinstance(v, str) and k and v for k, v in installed.items()):
        problems.append("installed (Lockfile-Pfad -> exakte Version) fehlt oder ist ungueltig")
    if not isinstance(advisories, list) or not advisories or not all(
            isinstance(a, str) and ADVISORY_ID.fullmatch(a) for a in advisories):
        problems.append("advisories (Liste von GHSA-/CVE-Kennungen) fehlt oder ist ungueltig")
    if entry.get("severity") not in BLOCKING:
        problems.append(f"severity (gepruefter Schweregrad: {'/'.join(BLOCKING)}) fehlt oder ist ungueltig")
    if "@" in str(entry.get("owner") or ""):
        problems.append("owner muss eine Rolle sein, keine E-Mail-Adresse")
    try:
        reviewed = dt.date.fromisoformat(str(entry.get("reviewed")))
        expires = dt.date.fromisoformat(str(entry.get("expires")))
    except ValueError:
        reviewed = expires = None
        problems.append("reviewed/expires kein ISO-Datum")
    if reviewed is not None and (reviewed > today or reviewed > expires):
        problems.append(f"Pruefdatum {reviewed.isoformat()} liegt in der Zukunft oder nach dem Ablauf")
    if problems:
        return problems

    nodes = item.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        return ["Bericht nennt keine Installationsorte (nodes)"]
    if not isinstance(lockfile, dict) or not isinstance(lockfile.get("packages"), dict):
        return ["Lockfile fehlt oder hat keine packages -- installierte Version nicht belegbar"]
    actual: dict[str, str] = {}
    for node in nodes:
        meta = lockfile["packages"].get(node)
        if not str(node).endswith("node_modules/" + name) or not isinstance(meta, dict) or not meta.get("version"):
            problems.append(f"Installationsort {node} nicht im Lockfile belegt")
            continue
        actual[str(node)] = str(meta["version"])
    if actual != installed:
        problems.append(f"installiert {json.dumps(actual, sort_keys=True)} != geprueft "
                        f"{json.dumps(installed, sort_keys=True)}")

    reported_severity = str(item.get("severity") or "")
    if SEVERITY_RANK.get(reported_severity, len(SEVERITY_RANK)) > SEVERITY_RANK[entry["severity"]]:
        problems.append(f"Schweregrad gestiegen: gemeldet {reported_severity or '?'}, geprueft {entry['severity']}")

    reported, unknown = _advisory_ids(item)
    if unknown:
        problems.append(f"Advisory ohne pruefbare Kennung: {', '.join(unknown)}")
    new = sorted(reported - set(advisories))
    if new:
        problems.append(f"nicht gepruefte Advisories: {', '.join(new)}")
    return problems


def evaluate(report: object, exceptions: list[dict], directory: str, today: dt.date,
             lockfile: dict | None = None) -> tuple[list[str], list[str]]:
    errors: list[str] = []
    notes: list[str] = []
    if not isinstance(report, dict):
        return ["npm audit lieferte keinen JSON-Bericht"], notes
    if report.get("error"):
        return [f"npm audit fehlgeschlagen (Scanner/Registry): {json.dumps(report['error'])[:300]}"], notes
    vulnerabilities = report.get("vulnerabilities")
    if not isinstance(vulnerabilities, dict) or "metadata" not in report:
        return ["npm audit-Bericht unvollstaendig (keine vulnerabilities/metadata)"], notes
    mine = {str(e.get("package")): e for e in exceptions if str(e.get("directory")) == directory}
    used: set[str] = set()
    for name, item in sorted(vulnerabilities.items()):
        item = item if isinstance(item, dict) else {}
        severity = str(item.get("severity") or "")
        if severity not in BLOCKING:
            continue
        entry = mine.get(name)
        if entry is None:
            errors.append(f"{directory}: {name} ({severity}) ohne gueltige Ausnahme")
            continue
        used.add(name)
        missing = [key for key in REQUIRED if not str(entry.get(key) or "").strip()]
        missing += [key for key in BOUND if not entry.get(key)]
        if missing:
            errors.append(f"{directory}: Ausnahme {name} unvollstaendig (fehlt: {', '.join(missing)})")
            continue
        try:
            expires = dt.date.fromisoformat(str(entry["expires"]))
        except ValueError:
            errors.append(f"{directory}: Ausnahme {name} mit ungueltigem Ablaufdatum {entry['expires']!r}")
            continue
        if expires < today:
            errors.append(f"{directory}: Ausnahme {name} abgelaufen am {expires.isoformat()}")
            continue
        problems = _check_binding(name, item, entry, lockfile, today)
        if problems:
            errors.extend(f"{directory}: Ausnahme {name} deckt den Fund nicht: {p}" for p in problems)
            continue
        stale = sorted(set(entry["advisories"]) - _advisory_ids(item)[0])
        if stale:
            notes.append(f"{directory}: Ausnahme {name}: nicht mehr gemeldet {', '.join(stale)} -- entfernen")
        notes.append(f"{directory}: {name} ({severity}) durch Ausnahme bis {expires.isoformat()} gedeckt "
                     f"({len(entry['advisories'])} Advisories, {json.dumps(entry['installed'], sort_keys=True)})")
    for name in sorted(set(mine) - used):
        notes.append(f"{directory}: Ausnahme {name} wird nicht mehr benoetigt -- entfernen")
    return errors, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True)
    parser.add_argument("--exceptions", required=True)
    parser.add_argument("--directory", required=True)
    parser.add_argument("--lockfile", default=None, help="Standard: <directory>/package-lock.json")
    parser.add_argument("--today", default=None, help="nur fuer Tests (ISO-Datum)")
    args = parser.parse_args(argv)
    try:
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"::error::npm audit-Bericht nicht lesbar: {exc}")
        return 1
    try:
        exceptions = json.loads(Path(args.exceptions).read_text(encoding="utf-8"))
        assert isinstance(exceptions, list)
    except (OSError, ValueError, AssertionError) as exc:
        print(f"::error::Ausnahmeliste nicht lesbar: {exc}")
        return 1
    lock_path = Path(args.lockfile) if args.lockfile else Path(args.directory) / "package-lock.json"
    try:
        lockfile = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        lockfile = None  # nur rot, wenn eine Ausnahme die Version belegen muss
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    errors, notes = evaluate(report, exceptions, args.directory, today, lockfile)
    for note in notes:
        print(f"::notice::{note}")
    for error in errors:
        print(f"::error::{error}")
    meta = report.get("metadata", {}).get("vulnerabilities") if isinstance(report, dict) else None
    print(f"Funde gesamt ({args.directory}): {json.dumps(meta)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
