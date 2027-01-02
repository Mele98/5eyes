"""KN3-B Nachtrag 2 (CTO-Entscheid 2026-11-19): eine Bandregel fuer alle
Konsumenten (reines Blatt, nur Standardbibliothek).

Ein Band 0/0 heisst "Obergrenze 0", nicht "keine Grenze": ein vom Profil
ausgeschlossener Bestand (z. B. Aktien bei Kapitalschutz, Band 0-0 %) ist
verletzt, sobald er > 0 ist. Ein Punktband min == max > 0 ist ebenso eine
echte Grenze. "Keine Grenze" gilt nur, wenn die Grenze wirklich fehlt (``None``,
z. B. keine Soll-Allokation oder ein Bucket ohne Bandangabe) -- dann ist das
Ergebnis fail-closed "nicht bewertbar", nie "im Band".

Dieselbe Regel wie die Classic-Oberflaeche (KN3-U, ``kn3-ui.js``
``aresBandOf``/``aresBandStatus``). Konsumenten: Review-Trigger
(services/review_engine.py), Live-Rebalancing
(services/portfolio_engine_live_rebalancing.py), Depotcheck inkl. PDF/Advisory-
Report (services/depot_check.py), SAA-Abgleich der Finalisierung
(services/product_eligibility_finalization.py).
"""
from __future__ import annotations

BAND_IN = "in_band"
BAND_BELOW = "below"
BAND_ABOVE = "above"
BAND_UNKNOWN = "not_evaluable"


def _as_int(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def band_status(current_bps, min_bps, max_bps) -> str:
    """``in_band``/``below``/``above``; ``not_evaluable`` nur ohne Grenze oder Ist."""
    current = _as_int(current_bps)
    low = _as_int(min_bps)
    high = _as_int(max_bps)
    if current is None or low is None or high is None or low > high:
        return BAND_UNKNOWN
    if current < low:
        return BAND_BELOW
    if current > high:
        return BAND_ABOVE
    return BAND_IN


def band_breach_bps(current_bps, min_bps, max_bps):
    """Abstand zur verletzten Grenze in bps (0 = im Band), ``None`` = nicht bewertbar."""
    status = band_status(current_bps, min_bps, max_bps)
    if status == BAND_UNKNOWN:
        return None
    if status == BAND_BELOW:
        return int(min_bps) - int(current_bps)
    if status == BAND_ABOVE:
        return int(current_bps) - int(max_bps)
    return 0


def in_band(current_bps, min_bps, max_bps):
    """``True``/``False``; ``None`` = nicht bewertbar (nie stillschweigend "im Band")."""
    status = band_status(current_bps, min_bps, max_bps)
    return None if status == BAND_UNKNOWN else status == BAND_IN


# H-306 rest2 Punkt 2 / H-310b: Punktband (min == max > 0). Entsteht fachlich
# gewollt, wenn die Liquiditaet genau die zwingende Zielreserve ist (Reserve auf
# dem SAA-Ceiling, auf das investierbare Vermoegen normiert; Beispiel: Reserve
# CHF 54'202.80 = 2.64 % von I). Die Reserve ist ein FRANKENBETRAG: verglichen
# wird die IST-Liquiditaet in CHF mit der verlangten Reserve in CHF, Toleranz
# +/- CHF 1 (Rappenrundung der Bewertung). Ein Vergleich der Depotquote mit der
# Zielquote haengt am Nenner (Depotwert statt investierbares Vermoegen) und
# braucht eine Toleranz -- beides entfaellt (H-310b, Pruefer B 5.5).
FIXED_BAND_ROUNDING_TOLERANCE_BPS = 0
FIXED_RESERVE_TOLERANCE_RAPPEN = 100
FIXED_LIQUIDITY_RESERVE_LABEL = "fixe Liquiditätsreserve"
FIXED_BAND_LABEL = "fix"


def is_fixed_band(min_bps, max_bps) -> bool:
    """``True`` fuer ein Punktband min == max > 0 (fixe Quote)."""
    low, high = _as_int(min_bps), _as_int(max_bps)
    return low is not None and high is not None and low == high and low > 0


def fixed_reserve_breach_rappen(current_rappen, reserve_rappen):
    """Abstand der IST-Liquiditaet zur verlangten Reserve in Rappen (0 = innerhalb
    +/- ``FIXED_RESERVE_TOLERANCE_RAPPEN``), ``None`` = nicht bewertbar."""
    current, reserve = _as_int(current_rappen), _as_int(reserve_rappen)
    if current is None or reserve is None or reserve < 0:
        return None
    gap = abs(current - reserve)
    return 0 if gap <= FIXED_RESERVE_TOLERANCE_RAPPEN else gap


def fixed_reserve_in_band(current_rappen, reserve_rappen):
    """EINE Regel fuer Depotcheck, Live-Rebalancing, Bericht und App: haelt das
    Depot die verlangte Reserve (CHF, +/- CHF 1)? ``None`` = nicht bewertbar."""
    breach = fixed_reserve_breach_rappen(current_rappen, reserve_rappen)
    return None if breach is None else breach == 0


def in_band_measured(current_bps, min_bps, max_bps, *, current_rappen=None, reserve_rappen=None):
    """``in_band`` fuer einen gemessenen Bestand; beim Punktband entscheidet der
    Frankenbetrag (``fixed_reserve_in_band``), ohne Betrag strikt in bps."""
    if is_fixed_band(min_bps, max_bps) and current_rappen is not None and reserve_rappen is not None:
        return fixed_reserve_in_band(current_rappen, reserve_rappen)
    return in_band(current_bps, min_bps, max_bps)


def in_band_amount(current_rappen, total_rappen, min_bps, max_bps, *, reserve_rappen=None):
    """H-318b (Koordinator: gerundet wird nur die Anzeige): ``in_band`` aus dem
    UNGERUNDETEN Anteil ``current_rappen / total_rappen`` -- ganzzahliger
    Kreuzvergleich ``current x 10000`` gegen ``Grenze x total``, keine
    Rundung auf ganze bps (75.004999 % ist ueber einer Obergrenze von 75 %).
    Punktband: Frankenbetrag wie ``in_band_measured``. ``None`` = nicht
    bewertbar (fehlende Grenze, kein Total)."""
    if is_fixed_band(min_bps, max_bps) and current_rappen is not None and reserve_rappen is not None:
        return fixed_reserve_in_band(current_rappen, reserve_rappen)
    current, total = _as_int(current_rappen), _as_int(total_rappen)
    low, high = _as_int(min_bps), _as_int(max_bps)
    if current is None or total is None or total <= 0 or low is None or high is None or low > high:
        return None
    scaled = current * 10000
    return low * total <= scaled <= high * total


def fixed_band_label(bucket: str) -> str:
    """Anzeigewort eines Punktbands (Liquiditaet: «fixe Liquiditätsreserve»)."""
    return FIXED_LIQUIDITY_RESERVE_LABEL if bucket == "liquidity" else FIXED_BAND_LABEL


def advisory_band_row(amount_rappen, total_rappen, min_bps, max_bps, *, target_rappen, target_bps,
                      strategy_rappen, advisory_rappen, reserve_rappen=0):
    """ist1 (H-378): Band und Urteil einer Anlageklasse auf dem Beratungsvermoegen
    vor Reserve B0 (Strategie S = B0 - R; ``reserve_rappen`` = Reserve in DIESER
    Klasse, sonst 0). Band (ungerundet) = (Grenze x S + 10'000 x R) / B0, Anzeige
    half-up; Urteil exakt ``(Grenze x S + 10'000 x R) x total <= a x 10'000 x B0``.
    Punktband: Frankenbetrag ``|a x B0 - Ziel x total| <= CHF 1 x B0`` (+/- CHF 1
    auf der heutigen Basis), Anzeige = ``target_bps``.
    Rueckgabe ``(band_min_bps, band_max_bps, in_band)``; ohne Grenzen ``None``."""
    if min_bps is None or max_bps is None:
        return None, None, None
    amount, total, advisory = int(amount_rappen), int(total_rappen), int(advisory_rappen)
    if is_fixed_band(min_bps, max_bps):
        gap = abs(amount * advisory - int(target_rappen) * total)
        return target_bps, target_bps, gap <= FIXED_RESERVE_TOLERANCE_RAPPEN * advisory
    extra = 10000 * int(reserve_rappen)
    lo_num = int(min_bps) * int(strategy_rappen) + extra
    hi_num = int(max_bps) * int(strategy_rappen) + extra
    low, high = (2 * lo_num + advisory) // (2 * advisory), (2 * hi_num + advisory) // (2 * advisory)
    return low, high, lo_num * total <= amount * 10000 * advisory <= hi_num * total
