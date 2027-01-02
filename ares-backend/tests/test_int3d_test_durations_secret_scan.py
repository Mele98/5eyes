"""[INT] Integration 3d: ``.test_durations`` besteht den Build-Kontext-Scan (AC-63).

Die Nachmessung aus CI-Laufzeiten (d7cd0ce4) uebernahm auch die Knoten-IDs
des Scanner-Selbsttests ``test_h226_b9_build_secret_scan`` (Parameter mit
Attrappen-Geheimnissen); der Container-Build (AC-63) brach deshalb ab. Diese
Knoten gehoeren nicht in die Datei (ohne Eintrag schaetzt pytest-split den
Mittelwert).
"""
from __future__ import annotations

import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BACKEND / "scripts"))

from build_context_manifest import scan_file  # noqa: E402


def test_test_durations_pass_the_build_context_secret_scan():
    data = (BACKEND / ".test_durations").read_bytes()
    assert scan_file("ares-backend/.test_durations", data) == []
