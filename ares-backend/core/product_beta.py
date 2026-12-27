"""H-332 (Koordinator 27.12.): Aktien-Beta eines Produkts -- EIN Parser fuer
Formular und CSV-Import.

Es gilt nur das Dezimalformat: ``1.30`` oder ``1,30``, hoechstens zwei
Nachkommastellen. Eine ganze Zahl ist eine ganze Zahl (``1`` = 1.00); das
fruehere Hundertstel-Format (``130`` = 1.30) entfaellt, weil es mehrdeutig
war (``1`` wurde still zu 0.01). Zulaessig ist 0 bis 5.00, alles andere wird
abgelehnt (``EquityBetaFormatError.kind``: ``format`` bzw. ``range``; die
Meldung steht in ``core.customer_terms.equity_beta_error_text``). Gespeichert
wird ``equity_beta_x100`` (130 = 1.30); der Export schreibt wieder dezimal
(``format_equity_beta``).

Leerraum (H-342 P2-1): am Rand wird er entfernt (``str.strip``, auch
Tabulator und geschuetztes Leerzeichen), fuer Formular, API und CSV gleich;
Leerraum im Wert (``1 30``) ist ein Formatfehler. Nur Leerraum = leer.

Stdlib-Blatt (architecture ratchets, FAN_OUT_EXEMPT_LEAVES): Schema und
Router teilen den Parser ohne neue Modulkopplung.
"""
from __future__ import annotations

#: Obergrenze des erfassbaren Betas (x100): 5.00.
EQUITY_BETA_MAX_X100 = 500
BETA_ERROR_FORMAT = "format"
BETA_ERROR_RANGE = "range"
_DIGITS = frozenset("0123456789")  # nur ASCII-Ziffern (str.isdigit liesse «²» zu)


class EquityBetaFormatError(ValueError):
    """Eingabe ist kein Beta im Dezimalformat von 0 bis 5.00."""

    def __init__(self, kind: str, value: str):
        super().__init__(kind, value)
        self.kind = kind
        self.value = value


def _digits(text: str, lo: int, hi: int) -> bool:
    return lo <= len(text) <= hi and all(ch in _DIGITS for ch in text)


def parse_equity_beta(value) -> int | None:
    """Beta-Eingabe (Text oder Zahl) -> ``equity_beta_x100``; leer -> ``None``.

    ``1`` -> 100, ``1.00`` -> 100, ``1,3`` -> 130, ``5`` -> 500;
    ``130``, ``5.01``, ``-1``, ``1.234``, ``1e0`` -> ``EquityBetaFormatError``."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise EquityBetaFormatError(BETA_ERROR_FORMAT, str(value))
    text = str(value).strip()
    if not text:
        return None
    whole, sep, frac = text.replace(",", ".", 1).partition(".")
    if not _digits(whole, 1, 3) or (sep and not _digits(frac, 1, 2)):
        raise EquityBetaFormatError(BETA_ERROR_FORMAT, text)
    x100 = int(whole) * 100 + int(frac.ljust(2, "0") if sep else "0")
    if x100 > EQUITY_BETA_MAX_X100:
        raise EquityBetaFormatError(BETA_ERROR_RANGE, text)
    return x100


def format_equity_beta(x100: int | None) -> str:
    """``equity_beta_x100`` -> Dezimaltext fuer Export und Formular (130 -> «1.30»)."""
    if x100 is None:
        return ""
    value = int(x100)
    return f"{value // 100}.{value % 100:02d}"
