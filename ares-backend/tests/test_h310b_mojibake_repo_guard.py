"""H-310b (Pruefer B, #1148-Auflage): doppelt kodierte Umlaute/Guillemets an
der Wurzel verhindern -- nicht nur in den sechs Depot-Check-Dateien
(tests/test_int3c_dc_mojibake.py), sondern in jeder Backend- und
Frontend-Quelle, aus der Kundentext entsteht.

Ausgenommen sind nur Dateien, die Mojibake absichtlich als Eingabe erkennen
und reparieren (Normalisierer); jede neue Ausnahme braucht hier einen Grund."""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
# UTF-8-Bytes von «, », ä, ö, ü, Ä, Ö, Ü, é als cp1252 gelesen.
MOJIBAKE = tuple(ch.encode("utf-8").decode("cp1252") for ch in "«»äöüÄÖÜé")
ROOTS = (("ares-backend", ("*.py",)),
         ("ares-desktop/frontend", ("*.js", "*.html", "*.ts", "*.tsx")))
SKIP_PARTS = {"node_modules", "dist", "vendor", "__pycache__", ".venv"}
# Normalisierer: erkennen/reparieren Mojibake in Eingaben (Altdaten, Importe).
NORMALIZERS = {
    "ares-backend/core/goal_vocabulary.py",
    "ares-backend/routers/wealth.py",
    "ares-backend/schemas/review.py",
    "ares-backend/services/cashflow_timeline.py",
    "ares-backend/services/goal_semantics.py",
    "ares-desktop/frontend/kn4-ui.js",
    # Waechter selbst (Testvektoren).
    "ares-backend/tests/test_int3c_dc_mojibake.py",
}


def _sources():
    for sub, patterns in ROOTS:
        for pattern in patterns:
            for path in (REPO / sub).rglob(pattern):
                if SKIP_PARTS.intersection(path.parts):
                    continue
                yield path.relative_to(REPO).as_posix(), path


def test_no_double_encoded_text_outside_the_normalizers():
    hits = []
    for rel, path in _sources():
        if rel in NORMALIZERS or rel.endswith("test_h310b_mojibake_repo_guard.py"):
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            hits.append((rel, 0, "kein UTF-8"))
            continue
        hits += [(rel, no, line.strip()[:80]) for no, line in enumerate(text.splitlines(), 1)
                 if any(seq in line for seq in MOJIBAKE)]
    assert hits == [], hits


def test_normalizer_allowlist_has_no_stale_entries():
    """Eine Ausnahme ohne Treffer ist eine Luecke fuer spaetere Regressionen."""
    stale = []
    for rel in sorted(NORMALIZERS):
        text = (REPO / rel).read_text(encoding="utf-8")
        if not any(seq in text for seq in MOJIBAKE):
            stale.append(rel)
    assert stale == [], stale


def test_guard_detects_a_planted_sequence(tmp_path):
    """Positivkontrolle: die Erkennung trifft die Form aus #1148."""
    line = "«Ihr heutiges Depot»".encode("utf-8").decode("cp1252")
    assert any(seq in line for seq in MOJIBAKE)
    assert not any(seq in "«Ihr heutiges Depot»" for seq in MOJIBAKE)
