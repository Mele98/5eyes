"""H-370 (mcdet): dieselben Eingaben liefern dieselben Monte-Carlo-Zahlen.

Befund (pkq2, Koordinator-Bild): der Fundament-Fall MX-FOUNDATION-01 zeigte ueber
getrennte Prozesslaeufe verschiedene Endwerte (P50 nach 20 Jahren CHF 781k bis
924k) und ein anderes Aufbrauchjahr (2051 statt 2052). Ursache: der Seed der
Allokations-Simulation (``_run_allocation_monte_carlo``) enthielt ``mandate_id``
und ``cma.id`` -- uuid4 der Datenbank, bei jeder Neuanlage anders. Derselbe
Kunde mit denselben Eingaben zog so nach jedem Neuladen des Demo-Falls, jeder
Neuerfassung oder jedem CMA-Reimport mit identischen Werten einen anderen
Wuerfel. Jetzt: Inhalts-Seed (``MC_SEED_SCHEME`` v2), nie Datenbank-IDs.

G1: am Basis-Kopf (tester/2026-12-27a @ f885b642) rot -- die beiden Prozesse
haben verschiedene uuid4-IDs und damit verschiedene Seeds.

mcq (H-375 F3): zwei Prozesse am selben Tag auf derselben Maschine belegen
keine Unabhaengigkeit von Wanduhr, Stichtag oder Installation -- die Mutanten
``date.today()``, ``start_year``, ``platform.node()`` und "CMA-Momente aus dem
Seed entfernt" ueberlebten. Deshalb ist der Fundament-Fall unter dem Stichtag
2027-01-02 jetzt fest gepinnt (Seed, P50 nach 20 Jahren in Rappen, Digest des
ganzen Payloads; unter Windows und Linux gleich), und der Quelltext-Waechter
kennt auch Uhr-, Umgebungs- und Rechnernamen-Aufrufe.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).resolve().parent / "h370_mc_seed_probe.py"

# mcq (H-375 F3): Pin des Fundament-Falls unter dem Stichtag 2027-01-02. Ein
# Seed-Teil aus Wanduhr, Stichtag/Jahr oder Rechnername ergibt hier (anderer
# Tag, anderes Jahr, CI-Runner) einen anderen Seed. Eine Aenderung dieser
# Werte ist eine Aenderung der MC-Zahlen jedes Falls: nur mit Begruendung im PR.
# mcq (H-375 F1): Standard 20'000 antithetische Pfade (Pfadzahl steht im
# Seed v3) und vektorisierter Kern (Ziehschema pcg64-...-antithetic-v1) --
# einmalig neuer Seed, neue Zahlen, neuer Payload (mit Rechennachweis).
# Vorher Seed 12392043631707437455 (2500 Pfade), P50 J20 71'044'468 Rp.,
# Digest fd798c45865e...a56aca014. Aufbrauchjahr unveraendert 2051. Der
# Digest ist plattformtreu (Rechennachweis ohne libm-abgeleitete Floats).
PIN_SEED = 612827840783379165
# zielwk3 (#1207, CTO-Entscheid 02.01.2027): neu gepinnt 83_277_162 -> 83_301_414.
# Der Seed ist unveraendert (612827840783379165, Schema v3-crn); geaendert haben
# sich die Eingaben des Fundament-Falls durch die gewollten Methodenaenderungen
# von #1207. Zerlegung (Bisect, je Prozesslauf dieser Probe): vor #1207
# 83_277_162; Kopf ohne 0929900a (Teuerung ACT/365.25) 83_274_018 (S-02
# Bezahlt-Pfad / zielwk2 -> andere Strategie); mit 0929900a 83_301_414.
# Unabhaengiger Beleg: die eingefrorene skalare Pfadschleife
# (tests/mc_scalar_reference.py, ohne vektorisierten Kern) auf denselben
# CRN-Ziehungen (20'000 x 44 x 5) und denselben Eingaben ergibt P50 J20 =
# 83_301_414 Rp, rappengenau gleich dem Kern. Die Teuerung der Ziele
# (core.inflation_time) mit Fraction nachgerechnet: Familienvermoegen 8.5 Mio.
# real, 02.01.2027 -> 31.12.2035 (3'285 Tage / 365.25): 971'793'002 Rp;
# Einkommensbruecke erste Zahlung 01.01.2033 (2'191 Tage): 19'681'581 Rp --
# Fraction und Blatt auf den Rappen gleich. Mutation: 1 Rappen mehr im Kern
# (SOLL-Cashflow Jahr 1) macht diesen Test rot.
PIN_P50_J20_RAPPEN = 83_301_414
# zielwk3: Digest aus demselben Grund neu (vorher d6dfd49bd98f...a96fa90b2). Die
# skalare Referenz liefert denselben ganzen Payload: jeder Schluessel ausser den
# Nachweisfeldern, die sie nicht kennt (F4, model_basis, mcq2-Zaehler), ist gleich.
# zielwk3 nach Merge mcq4 @75cd2da0: P50 J20 unveraendert (skalare Referenz mit
# der mcq4-Rundung erneut: 83_301_414, kein abweichender Schluessel). Digest neu,
# weil die Verzehr-Anzeigequote ueber DIE Prozentregel laeuft (HALF_UP aus k/n,
# 0 < p < 1 auf 1..99). Einzige Differenz im Digest-Payload gegenueber 48c8e3cb...:
# target_depletion_cumulative_pct_by_column Spalte 10 k=2 -> 2/20000 = 0.01 % und
# Spalte 11 k=19 -> 0.095 %: vorher 0, jetzt 1. Fraction-Orakel ueber alle 45
# Spalten (k aus target_depletion_cumulative_paths_by_column) = Payload.
PIN_MC_DIGEST = "359059aaa15ee4663b0fd38f246d53d77e31e15b718898d0c52f3a1e299aa93e"


def _probe(tmp_dir: Path, hashseed: str, valuation_iso: str = "2027-01-02") -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST")}
    env.update({
        "PYTHONHASHSEED": hashseed,
        "DB_PATH": str(tmp_dir / "h370.db"),
        "PYTHONDONTWRITEBYTECODE": "1",
    })
    out = subprocess.run(
        [sys.executable, str(PROBE), str(tmp_dir), valuation_iso], cwd=str(BACKEND), env=env,
        capture_output=True, text=True, timeout=900,
    )
    assert out.returncode == 0, (out.stdout[-2000:], out.stderr[-4000:])
    lines = [line for line in out.stdout.splitlines() if line.startswith("H370 ")]
    assert len(lines) == 1, out.stdout[-2000:]
    return json.loads(lines[0][5:])


def test_foundation_case_is_bit_identical_across_processes_and_hash_seeds(tmp_path):
    first = _probe(tmp_path / "a", "0")
    second = _probe(tmp_path / "b", "12345")
    # mcq (H-375 F3/F2): anderer Stichtag im selben Jahr -> derselbe Seed
    # (Horizont und Pfadzahl gleich). Unter v2 war er verschieden, weil die
    # Strategie um 18 bp anders ausfiel und im Seed stand.
    later = _probe(tmp_path / "c", "7", "2027-03-15")

    # Querschnitt: es sind wirklich zwei Datenbanken mit eigenen IDs ...
    assert first["mandate_id"] != second["mandate_id"]
    assert (first["hashseed"], second["hashseed"]) == ("0", "12345")
    # ... und eine echte Simulation (45 Jahresspalten, Verzehrfall).
    assert len(first["p50"]) == len(first["year_labels"]) > 20
    assert first["first_negative_p50_year"] is not None
    assert first["goal_count"] >= 1  # Ziel-Zeilen sind im Digest (ohne ihre uuid4)

    # Kern: Seed, jedes Quantil jedes Jahres, Aufbrauchjahr und der ganze
    # monte_carlo-Payload sind bitgleich.
    for key in ("seed", "year_labels", "p10", "p50", "p90",
                "first_negative_p50_year", "summary_terminal_p50", "goal_count", "mc_digest", "mc_digest_mcq2"):
        assert first[key] == second[key], key

    # mcq (H-375 F3): fester Pin -- faengt Seed-Teile, die zwischen zwei
    # Prozessen am selben Tag gleich bleiben (Uhr, Stichtag, Rechnername).
    assert first["valuation_date"] == "2027-01-02"
    assert first["seed"] == PIN_SEED
    assert first["p50"][20] == PIN_P50_J20_RAPPEN
    assert first["mc_digest"] == PIN_MC_DIGEST
    assert later["valuation_date"] == "2027-03-15"
    assert len(later["year_labels"]) == len(first["year_labels"])
    assert later["seed"] == first["seed"]
    # Querschnitt: der spaetere Stichtag rechnet wirklich mit anderen Eingaben.
    assert later["mc_digest"] != first["mc_digest"]


def test_seed_call_names_no_database_id():
    """Schneller Waechter (ergaenzt den Prozesstest): der Seed-Aufruf der
    Allokations-Simulation nennt keine Datenbank-ID, keine Wanduhr, keine
    PID und kein ``hash()``/``id()`` und beginnt mit der Schema-Version.

    mcq (H-375 F2, Schema v3): genau Schema, Horizont, Pfadzahl und die
    Anlageklassen -- kein Strategie-Input (Common Random Numbers)."""
    import inspect
    import re

    import services.portfolio_engine_mc_simulation as sim

    source = inspect.getsource(sim._run_allocation_monte_carlo)
    start = source.index("seed = _monte_carlo_seed(")
    call = source[start:source.index("\n    )\n", start)]
    assert "MC_SEED_SCHEME" in call.splitlines()[1]
    assert sim.MC_SEED_SCHEME == "allocation-mc-seed-v3-crn"
    parts = [line.strip().rstrip(",") for line in call.splitlines()[1:] if line.strip()]
    assert parts == ["MC_SEED_SCHEME", "horizon_years", "simulations", "list(BUCKET_FIELDS)"], parts
    for forbidden in (
        r"mandate_id", r"\.id\b", r"\bid\(", r"\bhash\(", r"uuid", r"time\(", r"now\(", r"getpid",
        # mcq (H-375 F3): Wanduhr, Stichtag/Jahr, Umgebung und Installation.
        r"today\(", r"\bdate\b", r"environ", r"getenv", r"node\(", r"platform", r"socket",
        r"start_year", r"valuation", r"\bclock\b", r"random\(",
        # mcq (H-375 F2): Strategie-Inputs.
        r"targets", r"sub_alloc", r"correlation", r"returns", r"vols", r"stress", r"rebalance",
        r"transaction_cost", r"cma\b", r"skew", r"kurt",
    ):
        assert not re.search(forbidden, call), forbidden
