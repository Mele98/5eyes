"""A1208b-04: woechentlicher Wartungslauf der Handelskalender-Jahrespflege.

Ruft ``calendar_maintenance_status(calendar_today())`` auf (Kalendertag
Europe/Zurich, die einzige Uhr des Kalenders) und schreibt bei Faelligkeit
Titel und Text fuer ein Issue. Der Text ist derselbe Hinweis wie in der
Administration (``trading_calendar_maintenance_notice``), ergaenzt um den
Verweis auf das Runbook; er enthaelt keine Personendaten.

Aufruf (Workflow .github/workflows/calendar_maintenance.yml):
    python scripts/calendar_maintenance_check.py --body-file issue.md

Ausgabe: ``due=true|false`` und ``title=`` (auch nach ``$GITHUB_OUTPUT``). Exit-Code 0,
ausser der Status ist nicht lesbar.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1] / "ares-backend"
ISSUE_TITLE = "Handelskalender-Jahrespflege fällig"
RUNBOOK = "docs/HANDELSKALENDER_JAHRESPFLEGE.md"


def issue_body(status: dict, today) -> str | None:
    """Issue-Text bei Faelligkeit, sonst ``None``."""
    from core.customer_terms import trading_calendar_maintenance_notice

    notice = trading_calendar_maintenance_notice(status)
    if notice is None:
        return None
    return (f"Stand {today.isoformat()} (Kalendertag Europe/Zurich), Kalenderversion "
            f"{status['calendar_version']}.\n\n{notice}\n\nCheckliste: `{RUNBOOK}`.\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--body-file", type=Path, required=True)
    args = parser.parse_args(argv)
    if str(BACKEND) not in sys.path:
        sys.path.insert(0, str(BACKEND))
    from services.trading_calendar import calendar_maintenance_status, calendar_today

    today = calendar_today()
    body = issue_body(calendar_maintenance_status(today), today)
    if body is not None:
        args.body_file.write_text(body, encoding="utf-8")
    lines = f"due={'true' if body is not None else 'false'}\ntitle={ISSUE_TITLE}\n"
    print(lines, end="")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            out.write(lines)
    return 0


if __name__ == "__main__":
    sys.exit(main())
