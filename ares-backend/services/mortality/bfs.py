"""BFSMortalityTable -- amtliche Schweizer Periodensterbetafel des BFS.

Quelle (amtlich, H-310 «bfs», 24.12.2026)
-----------------------------------------
Bundesamt fuer Statistik (BFS), «Vollstaendige jaehrliche Sterbetafel
(Maenner), 2013-2025» (su-d-01.04.02.02.04) und «... (Frauen), 2013-2025»
(su-d-01.04.02.02.05), Blatt 2025, Spalte Q(X) (Sterbewahrscheinlichkeit vom
Alter X bis X+1, geglaettet; Basis staendige Wohnbevoelkerung; Quellen BEVNAT,
STATPOP; (c) BFS). Publiziert 24.09.2026, abgerufen 24.12.2026 aus dem
BFS-Datenportal (DAM-Asset 36837712 Maenner, 36837717 Frauen; Download-Pfad
dam-api.bfs.admin.ch/hub/api/dam/assets/<Asset>/master; die Software ruft ihn
nie auf, die Tafel ist statisch). Die Rohdateien liegen unveraendert unter
ares-backend/data/mortality/ (SHA-256 siehe BFS_SOURCE_FILES); der Test
tests/test_bfs_sterbetafel_verified.py liest sie und prueft jede Zahl.

Altersbereich und Hoch-Alter-Schluss
------------------------------------
- Alter 0-99: BFS-Werte Q(X) unveraendert (volle Dateigenauigkeit). Die Tafel
  2025 ist die neueste beobachtete Periodentafel (die PX-Tabelle
  px-x-0102020300_102 enthaelt ab 2023 Modellprojektionen, nicht Beobachtung).
- Alter 100-118: Gompertz-Fortsetzung. Kleinste-Quadrate-Gerade durch
  ln(mu_x), mu_x = -ln(1 - q_x), ueber die BFS-Alter 90-99 je Geschlecht;
  q_x = 1 - exp(-exp(a + b*x)). Das Fenster 90-99 ergibt unter den geprueften
  (80-99, 85-99, 90-99) die flachste Fortsetzung und damit den laengsten,
  konservativsten Horizont; die damit berechnete Lebenserwartung e(x) weicht
  fuer JEDES Alter 0-99 hoechstens 0.052 Jahre von der BFS-Spalte E(X)
  (gerundet auf 0.1) ab.
- Alter 119: q = 1 (Schluss der Tafel, max_age = 119 wie bisher).
Die Werte unten sind aus den Rohdateien generiert, nicht abgetippt.

Lebenserwartung dieser Tafel (Produktformel life_expectancy, +0.5 Jahr):
e0 Maenner 82.68 (BFS 82.7), Frauen 86.27 (BFS 86.3); e65 Maenner 20.70
(BFS 20.7), Frauen 23.18 (BFS 23.2). Die frueher hier hartcodierten,
nicht belegten «BFS-2020-2022»-Naeherungswerte lagen um bis zu 3 Jahre
darunter (e0 79.7/83.6) und verkuerzten jeden Horizont.

Update-Strategie
----------------
Das BFS publiziert die jaehrliche Sterbetafel jedes Jahr (Herbst). Neue
Rohdateien ablegen, Tabellen neu generieren, BFS_TABLE_VERSION/BFS_SOURCE_FILES
und Vintage-Jahre nachfuehren; die Tafelversion steht im Horizontdatensatz
(services.mortality.horizon.planning_horizon_basis) und im Versions-Schluessel
des Horizontdatensatzes, damit Empfehlungen mit anderem Horizont als veraltet
erkannt werden.

is_stale_for_year() ist ein read-only Audit-Helper. Er BLOCKIERT den
Optimizer NICHT -- er liefert nur Sichtbarkeit ob die Tafel veraltet ist.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


# Tafel: BFS, vollstaendige jaehrliche Sterbetafel 2025 (Periodentafel).
BFS_TABLE_VERSION: str = "BFS-Sterbetafel-2025-Periode.v1"
BFS_TABLE_PERIOD_LABEL: str = "2025"
# W4-4 (H-314, LONGEVITY_TABLE_UNVERIFIED): die Tafel ist gegen die amtliche
# Rohdatei verifiziert (tests/test_bfs_sterbetafel_verified.py prueft jede Zahl
# und die SHA-256 der Rohdateien). Eine kuenftige Tafel ohne diesen Nachweis
# setzt False: dann steht in jedem Kanal ein Hinweis (keine Sperre).
BFS_TABLE_VERIFIED: bool = True
# Art der Tafel: Periodentafel (keine Generationentafel hinterlegt; eine solche
# nur mit Beleg, H-314 E-14).
BFS_TABLE_KIND: str = "period"
BFS_SOURCE_FILES: dict[str, dict[str, str]] = {
    "M": {
        "file": "su-d-01.04.02.02.04.xlsx",
        "bfs_dam_asset": "36837712",
        "sheet": "2025",
        "retrieved": "2026-12-24",
        "sha256": "465ccaf7a4b6e799af0f44e9a1c16b74529cdfdb1177cab4e44bf6ca311ba254",
    },
    "F": {
        "file": "su-d-01.04.02.02.05.xlsx",
        "bfs_dam_asset": "36837717",
        "sheet": "2025",
        "retrieved": "2026-12-24",
        "sha256": "b67fdbdadb715fbf89e574290c3e4403b59291bc230f250cfacc3543ff5f0179",
    },
}
# Letztes Alter mit BFS-Wert; danach Gompertz-Fortsetzung (Fit ueber 90-99).
BFS_LAST_TABULATED_AGE: int = 99
BFS_GOMPERTZ_FIT_AGES: tuple[int, int] = (90, 99)

# Vintage-Konstanten + Stale-Threshold (Sprint U-34). Periode 2025;
# Stale-Schwelle 5 Jahre = Publikations-Lag + Puffer.
BFS_VINTAGE_START_YEAR: int = 2025
BFS_VINTAGE_END_YEAR: int = 2025
BFS_STALE_THRESHOLD_YEARS: int = 5


def is_stale_for_year(
    reference_year: int,
    *,
    vintage_end_year: int = BFS_VINTAGE_END_YEAR,
    threshold_years: int = BFS_STALE_THRESHOLD_YEARS,
) -> bool:
    """True wenn die aktuelle BFS-Tafel relativ zum reference_year
    veraltet ist (> threshold_years seit Vintage-Ende).

    Audit-Helper. Optimizer arbeitet weiter mit der hardcoded Tafel,
    aber der Berater / Compliance-View kann den Stale-Status anzeigen.
    """
    if reference_year < vintage_end_year:
        return False
    return (reference_year - vintage_end_year) > threshold_years


# GENERIERT aus den BFS-Rohdateien (siehe Modul-Docstring), 120 Werte je
# Geschlecht (Alter 0..119): 0-99 BFS Q(X), 100-118 Gompertz-Fortsetzung,
# 119 = 1. Nicht von Hand aendern; tests/test_bfs_sterbetafel_verified.py
# vergleicht jede Zahl mit der Rohdatei.

_Q_MALE: tuple[float, ...] = (
    0.00400187429190868, 0.00026052761984707, 0.000121996491442324, 8.34488335623746e-05, 6.0950540813255e-05,  # Alter 0-4
    4.76148244114303e-05, 3.98508059574408e-05, 3.57919448152419e-05, 3.45549062253684e-05, 3.59197529903448e-05,  # Alter 5-9
    4.02697685074971e-05, 4.87719433887107e-05, 6.39188706468126e-05, 8.99661619198971e-05, 0.000130089819924501,  # Alter 10-14
    0.000183165804635417, 0.000240509651424144, 0.000294080446616836, 0.000337855454804217, 0.000367970059054286,  # Alter 15-19
    0.000383659905621666, 0.00038794342257221, 0.000385712826758119, 0.00038231307224352, 0.00038207412233913,  # Alter 20-24
    0.000385546710236438, 0.000392430846414165, 0.000402496294584606, 0.000415555568818357, 0.000431440244764485,  # Alter 25-29
    0.000449979142867494, 0.000470977493829312, 0.000494196677060906, 0.000519334578751283, 0.000546145072970685,  # Alter 30-34
    0.000574892675446738, 0.000606035232061328, 0.000640111571796586, 0.000677757853456159, 0.000719728797748647,  # Alter 35-39
    0.000766925201069765, 0.000820429582788096, 0.000881552445802102, 0.000951892498768948, 0.0010332251302464,  # Alter 40-44
    0.00112689604849291, 0.00123421027275363, 0.00135658006039972, 0.0014955028311909, 0.00165252924390737,  # Alter 45-49
    0.00182921914413946, 0.00202708312594843, 0.00224750766428214, 0.00249166225282164, 0.00276070126395675,  # Alter 50-54
    0.00305684237570916, 0.00338283271024596, 0.00374172872334134, 0.00413693626162496, 0.0045722563552558,  # Alter 55-59
    0.0050519376339146, 0.00558073640344238, 0.006163985597046, 0.00680767402401188, 0.0075185501832334,  # Alter 60-64
    0.00830427573368717, 0.00917353130561453, 0.0101361559287642, 0.0112033212235612, 0.0123877343813173,  # Alter 65-69
    0.0137038751281639, 0.0151682728836426, 0.0167998315547877, 0.0186202108980775, 0.0206549533767148,  # Alter 70-74
    0.0229366462908266, 0.0255048086922257, 0.0284067178514363, 0.031699123887898, 0.0354503930384492,  # Alter 75-79
    0.0397431992043938, 0.0446779199690072, 0.0503769419947745, 0.0569901459740577, 0.0646894511379277,  # Alter 80-84
    0.0736265504406086, 0.0839499666221063, 0.0958097015251967, 0.109350086031311, 0.124700228935731,  # Alter 85-89
    0.141961849874251, 0.161194464515614, 0.182398167236583, 0.205494634209787, 0.230327947461518,  # Alter 90-94
    0.25672612196391, 0.28445957709517, 0.313218885991984, 0.342611555622068, 0.37216245952,  # Alter 95-99
    0.4183272576905235, 0.45849193591169723, 0.5006237283385233, 0.5443768219914105, 0.5892994597461483,  # Alter 100-104
    0.6348326585346986, 0.6803168712055008, 0.7250088103073122, 0.7681101403021888, 0.8088086366234241,  # Alter 105-109
    0.8463306158068813, 0.8800010173355138, 0.9093047601135681, 0.9339405032424437, 0.9538565910550694,  # Alter 110-114
    0.9692597368071645, 0.9805906101035178, 0.9884668828780268, 0.9936022098706896, 1.0,  # Alter 115-119
)

_Q_FEMALE: tuple[float, ...] = (
    0.00304383260635355, 0.000141119990227916, 6.69783713861635e-05, 4.93273388487323e-05, 3.85734669883805e-05,  # Alter 0-4
    3.20343411000161e-05, 2.82583821840579e-05, 2.64826486184302e-05, 2.63715959492026e-05, 2.79094016476964e-05,  # Alter 5-9
    3.13965553535755e-05, 3.75499263686608e-05, 4.77540306746679e-05, 6.41313798516615e-05, 8.77822077503215e-05,  # Alter 10-14
    0.00011736565863326, 0.000147956819308139, 0.000174742759249202, 0.000193500466787474, 0.000201062852363201,  # Alter 15-19
    0.000196945989382219, 0.000185492721164884, 0.000171996693644888, 0.000160759218082311, 0.00015437612572113,  # Alter 20-24
    0.000152463581254435, 0.000154313500640306, 0.000159501090962569, 0.000167770431151605, 0.000178949014921969,  # Alter 25-29
    0.00019287477506157, 0.000209326341298979, 0.000227952711696193, 0.000248203655554781, 0.00026946097226007,  # Alter 30-34
    0.000291699877702381, 0.000315115192417955, 0.000339965778188664, 0.000366584309133495, 0.000395389740773335,  # Alter 35-39
    0.000426903602991416, 0.000461771566678181, 0.000500792186764087, 0.000544955367524855, 0.000595363087890983,  # Alter 40-44
    0.00065280431056023, 0.000718011365436767, 0.000791760589283092, 0.000874858383805069, 0.000968121825010735,  # Alter 45-49
    0.00107235282009266, 0.00118830487741305, 0.00131664172688838, 0.00145788733225545, 0.00161256832920322,  # Alter 50-54
    0.00178191869142781, 0.00196754718345021, 0.00217131016248174, 0.0023953552519767, 0.00264217317372423,  # Alter 55-59
    0.00291465950010803, 0.00321618851201786, 0.00355070188021982, 0.00392281555910228, 0.00433784677865752,  # Alter 60-64
    0.00480157649053409, 0.00532055894978666, 0.00590234878331929, 0.00655567054881252, 0.00729061979650018,  # Alter 65-69
    0.00811890198983157, 0.00905411702246843, 0.0101120987718312, 0.0113113212331242, 0.0126741209195752,  # Alter 70-74
    0.0142302095615827, 0.0160167852293851, 0.0180797192662912, 0.0204758507266412, 0.0232759725248778,  # Alter 75-79
    0.0265687421078528, 0.0304658356169352, 0.0351087855239404, 0.0406781129069126, 0.0473874153680137,  # Alter 80-84
    0.0554205187116592, 0.0649478658613443, 0.0761250011791049, 0.0890716018054978, 0.103844172405681,  # Alter 85-89
    0.120402999935068, 0.138575416190101, 0.158019315075932, 0.178193005275125, 0.198495373802658,  # Alter 90-94
    0.218865665949276, 0.23955322471572, 0.261007605984487, 0.283896923835486, 0.309139297290532,  # Alter 95-99
    0.34873135647998954, 0.3821226389233793, 0.41757639715041417, 0.45496310888535874, 0.49408623115289974,  # Alter 100-104
    0.5346746192750641, 0.5763771978158415, 0.6187611444601517, 0.6613149905909046, 0.7034580494677909,  # Alter 105-109
    0.7445573747245566, 0.7839529464640065, 0.8209909169766024, 0.8550635125284681, 0.8856526638794963,  # Alter 110-114
    0.912372839214643, 0.9350072397771081, 0.9535309684053127, 0.9681154854477595, 1.0,  # Alter 115-119
)

@dataclass(frozen=True)
class BFSMortalityTable:
    """Amtliche Schweizer BFS-Periodensterbetafel (siehe BFS_TABLE_VERSION)."""

    name: str = BFS_TABLE_VERSION
    max_age: int = 119
    vintage_start_year: int = BFS_VINTAGE_START_YEAR
    vintage_end_year: int = BFS_VINTAGE_END_YEAR
    _q_male: tuple[float, ...] = _Q_MALE
    _q_female: tuple[float, ...] = _Q_FEMALE

    def is_stale(self, reference_year: int) -> bool:
        """Wrapper um is_stale_for_year() — Convenience-Method.

        Sprint U-34 (2026-06-04): Audit-Helper, read-only.
        """
        return is_stale_for_year(
            reference_year,
            vintage_end_year=self.vintage_end_year,
        )

    def qx(self, age: int, sex: str) -> float:
        """Einjaehrige Sterbewahrscheinlichkeit bei Alter x."""
        if age < 0:
            raise ValueError(f"age must be >= 0, got {age}")
        if age >= self.max_age:
            return 1.0
        if sex == "M":
            return self._q_male[age]
        if sex == "F":
            return self._q_female[age]
        raise ValueError(f"sex must be 'M' or 'F', got '{sex}'")

    def survival_curve(self, current_age: int, sex: str) -> np.ndarray:
        """Returns S(t) — Wahrscheinlichkeit noch lebend nach t Jahren
        ab current_age. shape (max_age - current_age + 1,)."""
        if current_age < 0 or current_age > self.max_age:
            raise ValueError(f"current_age must be in [0, {self.max_age}], got {current_age}")
        if sex not in ("M", "F"):
            raise ValueError(f"sex must be 'M' or 'F', got '{sex}'")

        n = self.max_age - current_age + 1
        survival = np.empty(n, dtype=np.float64)
        survival[0] = 1.0
        for t in range(1, n):
            q_prev = self.qx(current_age + t - 1, sex)
            survival[t] = survival[t - 1] * (1.0 - q_prev)
        return survival

    def life_expectancy(self, current_age: int, sex: str) -> float:
        """Erwartete Lebensjahre nach current_age (e(x)).

        e(x) = sum_{t=1}^{max_age-current_age} S(t)
        Approximation: + 0.5 (Halbjahres-Korrektur fuer Sterbeverteilung im Jahr).
        """
        survival = self.survival_curve(current_age, sex)
        # e(x) = sum S(t) fuer t >= 1, + 0.5 Korrektur
        return float(np.sum(survival[1:]) + 0.5)


# Default-Instanz fuer Convenience-Import
BFS_PERIOD_TABLE = BFSMortalityTable()

# Historischer Importname (bestehende Pruefskripte importieren ihn). Er zeigt
# auf die aktuelle amtliche Tafel (BFS_TABLE_VERSION), NICHT auf die frueheren
# 2020-2022-Naeherungswerte; Produktcode importiert BFS_PERIOD_TABLE.
BFS_2020_2022 = BFS_PERIOD_TABLE
