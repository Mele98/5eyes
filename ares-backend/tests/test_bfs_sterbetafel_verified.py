"""H-310 «bfs» (24.12.2026): die Sterbetafel ist die amtliche BFS-Tafel.

Befund: services/mortality/bfs.py trug nicht belegte, von Hand gesetzte
«BFS-2020-2022»-Naeherungswerte; e0 lag bei 79.7 (M) / 83.6 (F), rund zwei
Jahre unter dem BFS. Jeder daraus abgeleitete Horizont war zu kurz.

Orakel: die unveraenderten BFS-Rohdateien unter ares-backend/data/mortality/
(Vollstaendige jaehrliche Sterbetafel 2013-2025, Blatt 2025). Dieser Test
liest sie mit eigener, produktunabhaengiger XLSX-Lesung (zipfile + XML),
prueft die SHA-256 gegen eine HIER gepinnte Pruefsumme, vergleicht jede Zahl
der Produkttafel und rechnet die Lebenserwartung selbst nach (Sterbetafel-
Standardformel mit L_x = (l_x + l_{x+1}) / 2 und der BFS-Restlebens-
erwartung E(99) als Schluss -- ohne die Gompertz-Fortsetzung des Produkts).
"""
from __future__ import annotations

import hashlib
import math
import sys
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import services.mortality.bfs as bfs  # noqa: E402

RAW_DIR = BACKEND_ROOT / "data" / "mortality"
# Unabhaengig vom Produkt gepinnt (Abruf 24.12.2026, dam-api.bfs.admin.ch).
RAW = {
    "M": ("su-d-01.04.02.02.04.xlsx", "465ccaf7a4b6e799af0f44e9a1c16b74529cdfdb1177cab4e44bf6ca311ba254"),
    "F": ("su-d-01.04.02.02.05.xlsx", "b67fdbdadb715fbf89e574290c3e4403b59291bc230f250cfacc3543ff5f0179"),
}
SHEET = "2025"
_M = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _read_sheet(path: Path, sheet: str) -> dict[int, tuple[float, float]]:
    """{Alter: (Q(X), E(X))} aus dem Blatt ``sheet`` der BFS-Datei."""
    ns = {"m": _M}
    with zipfile.ZipFile(path) as z:
        wb = ET.fromstring(z.read("xl/workbook.xml"))
        rels = {r.get("Id"): r.get("Target") for r in ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))}
        (target,) = [rels[s.get(f"{{{_R}}}id")] for s in wb.find("m:sheets", ns) if s.get("name") == sheet]
        strings = [
            "".join(t.text or "" for t in si.iter(f"{{{_M}}}t"))
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", ns)
        ]
        root = ET.fromstring(z.read("xl/" + target))
    rows: dict[int, tuple[float, float]] = {}
    for row in root.find("m:sheetData", ns):
        cells = {}
        for c in row:
            v = c.find("m:v", ns)
            if v is None:
                continue
            col = "".join(ch for ch in c.get("r") if ch.isalpha())
            cells[col] = strings[int(v.text)] if c.get("t") == "s" else v.text
        if cells.get("A", "").isdigit() and "B" in cells:
            rows[int(cells["A"])] = (float(cells["B"]), float(cells["E"]))
    return rows


@pytest.fixture(scope="module")
def raw():
    return {sex: _read_sheet(RAW_DIR / name, SHEET) for sex, (name, _sha) in RAW.items()}


def _table():
    return bfs.BFS_PERIOD_TABLE


def _oracle_e(rows: dict[int, tuple[float, float]], age: int) -> float:
    """Lebenserwartung e(x) nur aus der Rohdatei: l_x aus Q(X), L_x
    trapezfoermig, ab 99 die BFS-Restlebenserwartung E(99)."""
    l = [1.0]
    for x in range(age, 99):
        l.append(l[-1] * (1.0 - rows[x][0]))
    person_years = sum((l[i] + l[i + 1]) / 2.0 for i in range(len(l) - 1))
    return person_years + l[-1] * rows[99][1]


# ── Rohdatei und Tafelwerte ─────────────────────────────────────────────


@pytest.mark.parametrize("sex", ["M", "F"])
def test_raw_file_is_the_pinned_bfs_download(sex):
    name, sha = RAW[sex]
    assert hashlib.sha256((RAW_DIR / name).read_bytes()).hexdigest() == sha
    assert bfs.BFS_SOURCE_FILES[sex]["sha256"] == sha
    assert bfs.BFS_SOURCE_FILES[sex]["file"] == name
    assert bfs.BFS_SOURCE_FILES[sex]["sheet"] == SHEET


@pytest.mark.parametrize("sex", ["M", "F"])
def test_raw_sheet_covers_ages_0_to_99(raw, sex):
    assert sorted(raw[sex]) == list(range(100))


@pytest.mark.parametrize("sex", ["M", "F"])
def test_q_0_to_99_equal_bfs_file_exactly(raw, sex):
    table = _table()
    for age in range(100):
        assert table.qx(age, sex) == raw[sex][age][0], (sex, age)


@pytest.mark.parametrize("sex", ["M", "F"])
def test_tail_is_documented_gompertz_from_90_99(raw, sex):
    """Alter 100-118: Gompertz aus ln(-ln(1-q)) ueber 90-99; 119 = 1."""
    xs = list(range(90, 100))
    ys = [math.log(-math.log(1.0 - raw[sex][x][0])) for x in xs]
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    b = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sum((x - mx) ** 2 for x in xs)
    a = my - b * mx
    table = _table()
    for age in range(100, 119):
        expected = 1.0 - math.exp(-math.exp(a + b * age))
        assert table.qx(age, sex) == pytest.approx(expected, abs=1e-12), (sex, age)
    assert table.qx(119, sex) == 1.0
    assert table.max_age == 119
    q = [table.qx(age, sex) for age in range(30, 120)]
    assert all(later >= earlier for earlier, later in zip(q, q[1:]))


# ── Lebenserwartung gegen die BFS-Publikation ───────────────────────────


@pytest.mark.parametrize("sex", ["M", "F"])
@pytest.mark.parametrize("age", [0, 65])
def test_oracle_reproduces_published_bfs_life_expectancy(raw, sex, age):
    """Positivkontrolle des Orakels: die eigene Rechnung aus Q(X) trifft die
    BFS-Spalte E(X) (gerundet auf 0.1)."""
    assert abs(_oracle_e(raw[sex], age) - raw[sex][age][1]) <= 0.05


@pytest.mark.parametrize(
    ("sex", "age", "published"),
    [("M", 0, 82.7), ("F", 0, 86.3), ("M", 65, 20.7), ("F", 65, 23.2)],
)
def test_product_life_expectancy_matches_bfs(raw, sex, age, published):
    """e0 und e65 je Geschlecht auf +-0.05 Jahre am BFS-Wert (Rohdatei und
    hier ausgeschriebene Publikation muessen uebereinstimmen)."""
    assert raw[sex][age][1] == published
    product = _table().life_expectancy(age, sex)
    assert abs(product - published) <= 0.05, (sex, age, product)
    assert abs(product - _oracle_e(raw[sex], age)) <= 0.05, (sex, age, product)


@pytest.mark.parametrize("sex", ["M", "F"])
def test_product_life_expectancy_close_to_bfs_at_every_age(raw, sex):
    """Auch die Fortsetzung ueber 99 traegt: e(x) fuer jedes Alter 0-99
    hoechstens 0.06 Jahre neben der BFS-Spalte (Rundung 0.05 + Fortsetzung)."""
    table = _table()
    worst = max(abs(table.life_expectancy(age, sex) - raw[sex][age][1]) for age in range(100))
    assert worst <= 0.06, worst


def test_table_version_and_vintage():
    table = _table()
    assert bfs.BFS_TABLE_VERSION == "BFS-Sterbetafel-2025-Periode.v1"
    assert table.name == bfs.BFS_TABLE_VERSION
    assert bfs.BFS_TABLE_PERIOD_LABEL == SHEET
    assert (table.vintage_start_year, table.vintage_end_year) == (2025, 2025)


# ── Horizontdatensatz, Kundentext, Dario-Fall ───────────────────────────


def _mandate(**kw):
    base = dict(
        life_expectancy_year=None, jurisdiction="CH", use_mortality_simulation=0,
        client_birth_year=None, client_sex=None, client=None,
    )
    base.update(kw)
    return SimpleNamespace(**base)


@pytest.fixture()
def clock_2026(monkeypatch):
    from datetime import date

    import services.mortality.horizon as horizon

    monkeypatch.setattr(horizon, "_bound_valuation_date", lambda: date(2026, 12, 24))
    return horizon


def test_horizon_basis_carries_table_version_and_source_text(clock_2026):
    horizon = clock_2026
    client = SimpleNamespace(date_of_birth="1998-09-12", salutation="Herr")
    basis = horizon.planning_horizon_basis(_mandate(client=client), client=client)
    assert basis["source"] == bfs.BFS_TABLE_VERSION
    assert basis["table_version"] == bfs.BFS_TABLE_VERSION
    assert basis["table_period"] == "2025"
    assert bfs.BFS_TABLE_VERSION in basis["version"]
    assert "Quelle: BFS, Sterbetafel 2025, Periodentafel" in basis["text"]


def test_dario_28_male_new_end_year(clock_2026):
    """Dario (Herr, geboren 12.09.1998, Bezugsjahr 2026): Median-Horizont
    nach der BFS-Tafel 2025 Ende 2084, 80-%-Quantil 2091 (vorher mit der
    Naeherung 2082 bzw. 2090)."""
    horizon = clock_2026
    client = SimpleNamespace(date_of_birth="1998-09-12", salutation="Herr")
    basis = horizon.planning_horizon_basis(_mandate(client=client), client=client)
    assert basis["year"] == 2084
    assert basis["longevity_year_p80"] == 2091
    assert "Lebensende 2084" in basis["text"]


def test_mortality_table_snapshot_field_only_with_table_reference(clock_2026):
    """Hash-Beitrag nur, wenn der Horizont aus der Tafel kommt."""
    horizon = clock_2026
    with_table = _mandate(client_birth_year=1970, client_sex="M")
    assert horizon.mortality_table_snapshot_fields(with_table) == {
        "mortality_table": bfs.BFS_TABLE_VERSION,
    }
    assert horizon.mortality_table_snapshot_fields(_mandate()) == {}
    assert horizon.mortality_table_snapshot_fields(
        _mandate(client_birth_year=1970, client_sex="M", jurisdiction="DE"),
    ) == {}
    assert horizon.mortality_table_snapshot_fields(
        _mandate(client_birth_year=1970, client_sex="M", life_expectancy_year=2060),
    ) == {}
    assert horizon.mortality_table_snapshot_fields(None) == {}
