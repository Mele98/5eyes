"""C305-01 (Codex H-305, ``h305_edges.py <repo> fee``) am frei waehlbaren Kopf.

Warum eine Kopie: ``h305_edges.py`` pinnt den Schnappschuss fest auf
76a5b751 (#1128) und kann deshalb an einem spaeteren Kopf nie gruen werden.
Diese Kopie nimmt den Kopf als Argument (Standard HEAD) und prueft genau
Codex' drei Zusicherungen unveraendert, dazu die Abnahmepunkte aus H-305
(Vergleichsseite nie «net», Nullsatz MIT Vereinbarung = vereinbart 0 netto,
Herkunft getrennt vom Abzug).

    python -B h305_fee_head.py <repo> [<sha> | .]   (. = Arbeitsbaum)
"""
import io
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

repo = Path(sys.argv[1]).resolve()
sha = sys.argv[2] if len(sys.argv) > 2 else "HEAD"
with tempfile.TemporaryDirectory(prefix="h305fee-", ignore_cleanup_errors=True) as t:
    for k in "HOME USERPROFILE APPDATA LOCALAPPDATA TEMP TMP".split():
        os.environ[k] = t
    os.environ.update(DB_PATH=t + "/synthetic.db", DATABASE_URL="", PYTHONDONTWRITEBYTECODE="1")
    if sha == ".":  # Arbeitsbaum (Mutationsprobe vor dem Commit)
        root = repo
    else:
        raw = subprocess.check_output(["git", "-C", str(repo), "archive", "--format=zip", sha, "ares-backend"])
        with zipfile.ZipFile(io.BytesIO(raw)) as f:
            f.extractall(t)
        root = Path(t)
    sys.path.insert(0, str(root / "ares-backend"))
    import services.backtest_strategy as b

    # --- Codex H-305 (unveraendert) ---
    assert b._cost_context(30, 0, "fee_agreement")["cost_basis"]["strategy"] == "net"
    assert b._cost_context(0, 0, "gross")["cost_basis"]["strategy"] == "gross"
    cc = b._cost_context(30, 20, "user_input")
    print("user-input only", cc)
    assert "net" not in cc["cost_basis"].values(), "contract-free assumption emitted as net"

    # --- Abnahmepunkte H-305 C305-01 ---
    assert cc["fee_origin"] == {"strategy": "assumed_user_input", "benchmark": "assumed_user_input"}, cc
    assert cc["fee_deduction"]["strategy"]["annual_bps"] == 30, cc
    assert cc["fee_deduction"]["benchmark"]["annual_bps"] == 20, cc
    mandate = b._cost_context(0, 25, "fee_agreement", "mandate_recommendation_run")
    assert mandate["fee_origin"]["strategy"] == "agreed_mandate", mandate
    assert mandate["cost_basis"] == {"strategy": "net", "benchmark": "assumed"}, mandate  # Nullsatz vereinbart
    firm = b._cost_context(30, 0, "fee_agreement", "firm_current_policy")
    assert firm["fee_origin"]["strategy"] == "firm_policy_not_mandate_specific", firm
    for fee_basis in ("fee_agreement", "user_input", "gross"):
        for bm in (0, 20):
            got = b._cost_context(30, bm, fee_basis)
            assert got["cost_basis"]["benchmark"] != "net", got  # Vergleich ohne Kundenvereinbarung
    print("C305-01 green at", sha)
