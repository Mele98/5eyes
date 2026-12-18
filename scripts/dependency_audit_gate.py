#!/usr/bin/env python3
"""H-217 C-G1-05: fail-closed Gate fuer Abhaengigkeits-Schwachstellen (npm).

Liest den JSON-Bericht von ``npm audit --json`` (vollstaendig, inkl. Build-/Dev-
Abhaengigkeiten) und die versionierten Ausnahmen in
``docs/security/dependency-exceptions.json``.

Rot (Exit 1), wenn
- der Bericht fehlt, nicht parsbar ist oder einen Scanner-/Registryfehler meldet;
- ein Fund mit Schweregrad ``high``/``critical`` ohne gueltige Ausnahme besteht;
- eine verwendete Ausnahme abgelaufen ist oder Pflichtangaben fehlen.
Eine Ausnahme gilt je Verzeichnis und Paket, braucht Begruendung, Exposition,
Kompensation, Verantwortlichen, Ablaufdatum und den Upgrade-Weg. Nicht mehr
benoetigte Ausnahmen werden gemeldet (Aufraeumen), aber nicht rot.
Nur Standardbibliothek; keine Netzwerkzugriffe.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

BLOCKING = ("high", "critical")
REQUIRED = ("directory", "package", "reason", "exposure", "compensation", "owner", "expires", "upgrade_path")


def evaluate(report: object, exceptions: list[dict], directory: str, today: dt.date) -> tuple[list[str], list[str]]:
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
        severity = str((item or {}).get("severity") or "")
        if severity not in BLOCKING:
            continue
        entry = mine.get(name)
        if entry is None:
            errors.append(f"{directory}: {name} ({severity}) ohne gueltige Ausnahme")
            continue
        used.add(name)
        missing = [key for key in REQUIRED if not str(entry.get(key) or "").strip()]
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
        else:
            notes.append(f"{directory}: {name} ({severity}) durch Ausnahme bis {expires.isoformat()} gedeckt")
    for name in sorted(set(mine) - used):
        notes.append(f"{directory}: Ausnahme {name} wird nicht mehr benoetigt -- entfernen")
    return errors, notes


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True)
    parser.add_argument("--exceptions", required=True)
    parser.add_argument("--directory", required=True)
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
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    errors, notes = evaluate(report, exceptions, args.directory, today)
    for note in notes:
        print(f"::notice::{note}")
    for error in errors:
        print(f"::error::{error}")
    meta = report.get("metadata", {}).get("vulnerabilities") if isinstance(report, dict) else None
    print(f"Funde gesamt ({args.directory}): {json.dumps(meta)}")
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
