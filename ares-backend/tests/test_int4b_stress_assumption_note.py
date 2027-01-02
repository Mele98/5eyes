"""int4b [INT] #1164 x #1171: die Annahme ohne Beleg (Codex C-H333-03,
Liquiditaet 1973) steht auch im gegliederten Kundenhinweis ``currency_note``
(H-317b, Abschnitt «Datengrundlage»), nicht nur im Berater-Fliesstext.

#1164 behauptet «nennt die Annahme in allen Kanaelen (Kunde ueber
currency_note)»; #1171 hat ``currency_note`` auf ``stress_note`` umgestellt."""
from services.backtest_stress import stress_currency_context

ASSUMPTION = "Annahme ohne Beleg: Liquidität 1973 (Ölkrise + Stagflation 1973-1974)"


def _section(note: str, heading: str) -> str:
    start = note.index(heading)
    rest = note[start + len(heading):]
    ends = [rest.index(h) for h in ("Wechselkurse", "Grenzen") if h in rest and h != heading]
    return rest[: min(ends)] if ends else rest


def test_customer_note_names_assumption_under_datengrundlage():
    for ccy in ("CHF", "EUR"):
        ctx = stress_currency_context(ccy, [])
        assert ASSUMPTION in ctx["source_note"]
        note = ctx["currency_note"]
        assert note.count(ASSUMPTION) == 1, (ccy, note)
        assert ASSUMPTION in _section(note, "Datengrundlage"), (ccy, note)


def test_assumption_follows_secondary_source_line():
    note = stress_currency_context("CHF", [])["currency_note"]
    basis = _section(note, "Datengrundlage")
    assert basis.index("Sekundärquelle") < basis.index("Annahme ohne Beleg")
