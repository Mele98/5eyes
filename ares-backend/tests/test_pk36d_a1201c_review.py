"""PK-36d: Befunde des Pruefers A1201c (H-380) zu #1201.

* A1201c-01 Record ohne eigenen Pruefwert und ohne Abgleich mit seiner
            Bindungszeile (Reihe, Version, Pruefwerte) -> jetzt
            Siegel der Installation (H-389: ``seal_key_id``/``seal``, HMAC mit
            dem Installationsschluessel, typisiert kanonisch) und
            Zeilenabgleich, sonst «nicht reproduzierbar».
* A1201c-02 Record ohne Jahresrendite warf ``KeyError`` (500) -> Sperre mit Grund.
* A1201c-03 ``stress_table``: maximaler Verlust immer rot -> rot nur bei negativ
            angezeigtem Wert.
* A1201c-04 Sharpe an der Rundungsgrenze (Streuung 1e-6 bp) ergab ~710 Mio ->
            Rauschgrenze: Quadratsumme <= n x q^2 (q = 1e-6 bp) = nicht messbar.
* A1201c-05 Tracking Error nach Gebuehren im nicht gleichwertigen Vergleich
            (Altcode H-324) -> nicht ausgewiesen, TE vor Gebuehren bleibt.

Fester Stichtag 02.01.2027; Orakel unabhaengig (hmac/hashlib/json, Fraction).
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import json
import math
from datetime import datetime, timezone
from fractions import Fraction

import pytest

from tests.test_pk36_nav_im_backtest import (  # noqa: F401 - Fixture und Helfer
    _classes, _mandate, _run, _seed_fund, _seed_fx, sf,
)
from models.mandates import Mandate


@pytest.fixture(autouse=True)
def _frozen_date(time_machine):
    time_machine.move_to(datetime(2027, 1, 2, 9, 0, tzinfo=timezone.utc), tick=False)


def _oracle_seal(record: dict, kek: bytes | None = None) -> tuple[str, str]:
    """Unabhaengiges Orakel des Installationssiegels (H-389): Schluessel aus
    der KEK, Schluessel-ID, HMAC ueber Domaene + kanonisches JSON ohne Siegel."""
    if kek is None:
        from services.tenant_crypto import _resolve_master_kek
        kek = _resolve_master_kek()
    key = hmac.new(kek, b"Ares\x00ares/install-seal/key/1\x00", hashlib.sha256).digest()
    key_id = hmac.new(key, b"Ares\x00ares/install-seal/key-id/1\x00", hashlib.sha256).hexdigest()[:16]
    body = {k: v for k, v in record.items() if k not in ("seal_key_id", "seal")}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    mac = hmac.new(key, b"Ares\x00ares/fund-series-record/2\x00" + text.encode("utf-8"), hashlib.sha256).hexdigest()
    return key_id, mac


def _reseal(record: dict, kek: bytes | None = None) -> None:
    record["seal_key_id"], record["seal"] = _oracle_seal(record, kek)


def _bind(sf, mid):
    from services.backtest_strategy import fund_series_binding

    with sf() as s:
        return json.loads(json.dumps(fund_series_binding(s, s.get(Mandate, mid)), sort_keys=True))


def _setup(sf):
    _classes(sf)
    _seed_fx(sf)
    _seed_fund(sf)
    mid = _mandate(sf)
    live = _run(sf, mid)
    return mid, live["fund_series"][0]["known_at"], live


def _cause(res):
    return (res.get("blocked") or {}).get("cause")


# ---------------------------------------------------------------------------
# A1201c-01: eigener Pruefwert und Abgleich mit der Bindungszeile
# ---------------------------------------------------------------------------
def test_record_carries_its_own_checksum_and_replays_bit_identically(sf):
    mid, known, live = _setup(sf)
    binding = _bind(sf, mid)
    record = binding[0][5]
    assert record["record"] == "fund-series-record.v3"  # H-396 (A1210c-13)
    assert (record["seal_key_id"], record["seal"]) == _oracle_seal(record)
    assert "record_sha256" not in record
    replay = _run(sf, mid, known_at=known, fund_replay=binding)
    assert replay.get("blocked") is None
    assert replay["soll"]["rebalanced"]["wealth_path_rappen"] == live["soll"]["rebalanced"]["wealth_path_rappen"]


def _mutate(binding, how):
    bad = copy.deepcopy(binding)
    row = bad[0]
    if how == "returns_value":        # Pruefer R3: «1/2» fuer ein Jahr, Analyse-Hashes neu gerechnet
        year = sorted(row[5]["returns_exact"])[-1]
        row[5]["returns_exact"][year] = "1/2"
    elif how == "row_points_sha":     # R6: Punkte-Pruefwert der Zeile geaendert
        row[4] = "0" * 64
    elif how == "row_version":        # Zeilenversion geaendert
        row[2] = int(row[2]) + 1
    elif how == "record_version":     # R7: Version im Record geaendert (Siegel neu gerechnet)
        row[5]["series"]["version"] = 999
        _reseal(row[5])
    elif how == "row_state_sha":
        row[3] = "f" * 64
    elif how == "row_series_id":
        row[1] = "s-anderer"
    elif how == "no_checksum":        # Record v2 ohne Siegel
        row[5].pop("seal")
    elif how == "old_record_version":  # v1-Record (vor A1201c) ist nicht reproduzierbar
        row[5]["record"] = "fund-series-record.v1"
        _reseal(row[5])
    elif how == "unkeyed_rehash":     # H-389: Angreifer mit DB-Schreibrecht, ohne Schluessel
        year = sorted(row[5]["returns_exact"])[-1]
        row[5]["returns_exact"][year] = "1/2"
        _reseal(row[5], kek=b"geratener-schluessel-" + b"0" * 24)
    elif how == "forged_unkeyed_sha":  # Pruefer R9 (A1210b): Wert gefaelscht, ungeschluesselter Pruefwert neu
        year = sorted(row[5]["returns_exact"])[-1]
        row[5]["returns_exact"][year] = "1/2"
        body = {k: v for k, v in row[5].items() if k not in ("record_sha256", "seal_key_id", "seal")}
        text = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        row[5]["record_sha256"] = hashlib.sha256(b"Ares\x00ares/fund-series-record/2\x00" + text.encode("utf-8")).hexdigest()
    elif how == "foreign_key_id":     # H-389: Schluessel-ID nicht im Ring
        row[5]["seal_key_id"] = "0" * 16
    elif how == "bool_version":       # True == 1 darf nicht als Version 1 gelten
        row[2] = True if row[2] == 1 else row[2]
        row[5]["series"]["version"] = True if row[5]["series"]["version"] == 1 else row[5]["series"]["version"]
        _reseal(row[5])
    return bad


@pytest.mark.parametrize("how", ["returns_value", "row_points_sha", "row_version", "record_version",
                                 "row_state_sha", "row_series_id", "no_checksum", "old_record_version",
                                 "bool_version", "unkeyed_rehash", "forged_unkeyed_sha", "foreign_key_id"])
def test_record_inconsistent_with_its_row_or_checksum_is_not_reproducible(sf, how):
    mid, known, _live = _setup(sf)
    binding = _bind(sf, mid)
    assert binding[0][2] == 1  # Version 1 (Voraussetzung des bool-Falls)
    res = _run(sf, mid, known_at=known, fund_replay=_mutate(binding, how))
    assert _cause(res) == "not_reproducible", how


def _rotate(monkeypatch, *, keep_old: bool) -> None:
    from cryptography.fernet import Fernet

    from services import tenant_crypto
    old = tenant_crypto.settings.tenant_master_kek
    monkeypatch.setattr(tenant_crypto.settings, "tenant_master_kek", Fernet.generate_key().decode("ascii"))
    monkeypatch.setattr(tenant_crypto.settings, "tenant_master_kek_retired", old if keep_old else "")


@pytest.mark.parametrize("keep_old, cause", [(True, None), (False, "not_reproducible")])
def test_kek_rotation_keeps_old_records_verifiable_with_the_key_in_the_ring(sf, monkeypatch, keep_old, cause):
    """H-389: nach einer Rotation bleibt ein alter Record pruefbar, solange
    seine Schluessel-ID im Ring steht; sonst fail-closed mit Grund."""
    mid, known, live = _setup(sf)
    binding = _bind(sf, mid)
    _rotate(monkeypatch, keep_old=keep_old)
    res = _run(sf, mid, known_at=known, fund_replay=binding)
    assert _cause(res) == cause
    if cause is None:
        assert res["soll"]["rebalanced"]["wealth_path_rappen"] == live["soll"]["rebalanced"]["wealth_path_rappen"]
        fresh = _bind(sf, mid)[0][5]  # neue Records mit dem neuen Schluessel
        assert fresh["seal_key_id"] != binding[0][5]["seal_key_id"]


def test_kek_rotation_is_not_a_change_of_the_fund_data(sf, monkeypatch):
    """H-389: der Hinweis «Fondsdaten geaendert» vergleicht den Inhalt ohne Siegel."""
    from services.backtest_strategy import fund_series_binding_content

    mid, _known, _live = _setup(sf)
    before = _bind(sf, mid)
    _rotate(monkeypatch, keep_old=True)
    after = _bind(sf, mid)
    assert after != before
    assert fund_series_binding_content(after) == fund_series_binding_content(before)


# ---------------------------------------------------------------------------
# A1201c-02: fehlendes Jahr im Record -> Sperre mit Grund statt KeyError
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("value", [None, "", "x/0", "abc", 0.5])
def test_missing_or_broken_year_in_a_consistent_record_is_a_typed_block(sf, value):
    mid, known, _live = _setup(sf)
    binding = _bind(sf, mid)
    record = binding[0][5]
    year = sorted(record["returns_exact"])[-1]
    if value is None:
        del record["returns_exact"][year]
    else:
        record["returns_exact"][year] = value
    _reseal(record)  # Record in sich stimmig (mit dem Schluessel der Installation)
    res = _run(sf, mid, known_at=known, fund_replay=binding)
    assert _cause(res) == "not_reproducible"
    assert res["blocked"]["advisor_action"] == "Depot-Check neu speichern."


def test_missing_year_in_the_depotcheck_pdf_path_is_a_reason_not_a_500(sf):
    from tests.test_pk36c_a1201b_review import BENCH, GATE, K
    from routers.pdf_reports import _build_depotcheck_performance

    mid, _known, _live = _setup(sf)
    binding = _bind(sf, mid)
    record = binding[0][5]
    del record["returns_exact"][sorted(record["returns_exact"])[-1]]
    _reseal(record)
    with sf() as s:
        perf = _build_depotcheck_performance(s.get(Mandate, mid), s, GATE, benchmark=BENCH, known_at=K,
                                             fund_replay=binding)
    assert perf["data_pending"] is True and perf["unavailable"]["cause"] == "not_reproducible"


# ---------------------------------------------------------------------------
# A1201c-03: Stresstabelle rot nur bei negativ angezeigtem Wert
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("drawdown_bps, cumul_bps, loss_red, cumul_red", [
    (0, 0, False, False), (4, -4, False, False), (6, -6, True, True), (1287, 377, True, False),
])
def test_stress_table_is_red_only_when_the_shown_value_is_negative(drawdown_bps, cumul_bps, loss_red, cumul_red):
    from services.pdf.components.stress_table import make_stress_table

    table = make_stress_table([{"label": "Globale Finanzkrise 2008", "period": "2008-2009",
                                "cumulative_return_bps": cumul_bps, "max_drawdown_bps": drawdown_bps}])
    row = table._cellvalues[1]
    assert ("#7f1d1d" in row[3].text) is loss_red, row[3].text
    assert ("#7f1d1d" in row[2].text) is cumul_red, row[2].text


def test_every_negative_colour_site_in_the_stress_table_checks_the_shown_text():
    import ast

    from tests.test_pk36_nav_im_backtest import BACKEND

    source = (BACKEND / "services/pdf/components/stress_table.py").read_text(encoding="utf-8")
    assert '#7f1d1d"' not in source.replace('LOSS_COLOR_HEX = "#7f1d1d"', "")  # nur die eine Konstante
    tree = ast.parse(source)
    assert len([n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") ==
                "sign_tone"]) == 1  # nur in _loss_color (H-389: eine Farbregel)
    uses = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "LOSS_COLOR_HEX"
            and isinstance(n.ctx, ast.Load)]
    assert len(uses) == 1
    assert len([n for n in ast.walk(tree) if isinstance(n, ast.Call) and getattr(n.func, "id", "") ==
                "_loss_color"]) == 5  # Einzel-, Hypothese- (2) und Ereignistabelle (2)


@pytest.mark.parametrize("text, red", [("0.0 %", False), ("-0.1 %", True), ("−12.9 %", True), ("+3.8 %", False),
                                       ("CHF 0", False), ("-CHF 12", True)])
def test_loss_colour_rule(text, red):
    from services.pdf.components.stress_table import _loss_color

    assert (_loss_color(text, "#000000") == "#7f1d1d") is red


# ---------------------------------------------------------------------------
# A1201c-04: Sharpe-Rauschgrenze
# ---------------------------------------------------------------------------
def _sharpe_oracle(returns, risk_free, periods):
    exact = [Fraction(repr(r)) - Fraction(repr(float(f))) for r, f in zip(returns, risk_free)]
    n = len(exact)
    mean = sum(exact, Fraction(0)) / n
    ss = sum(((e - mean) ** 2 for e in exact), Fraction(0))
    if ss <= n * Fraction(1, 10 ** 6) ** 2:
        return None
    return round(float(mean) / math.sqrt(float(ss) / (n - 1)) * math.sqrt(periods) * 100)


@pytest.mark.parametrize("delta, measurable", [
    (Fraction(1, 10 ** 6), False),        # eine Rundungseinheit (Pruefer: Sharpe ~710 Mio)
    (Fraction(25, 10 ** 7), False),       # genau an der Grenze: 0.8 x 2.5^2 = 5 = n -> nicht messbar
    (Fraction(26, 10 ** 7), True),        # knapp darueber
    (Fraction(1, 10 ** 4), True),
])
def test_sharpe_dispersion_below_the_data_resolution_is_not_measurable(delta, measurable):
    from services.backtest_strategy import NOTE_NO_DISPERSION, _excess_return_sharpe_x100, compute_metrics

    base = [Fraction(12345670, 10 ** 5) + k for k in range(1, 6)]   # 123.4567 + k
    base[0] += delta
    returns = [float(b) for b in base]
    assert [Fraction(repr(r)) for r in returns] == base             # exakt darstellbar
    risk_free = [30 + k for k in range(1, 6)]
    got = _excess_return_sharpe_x100(returns, risk_free, 1)
    assert (got is not None) is measurable
    oracle = _sharpe_oracle(returns, risk_free, 1)
    assert (got is None and oracle is None) or abs(got - oracle) <= max(1, abs(oracle) * 1e-8)
    if not measurable:
        wealth = [(2020, 100_000_00)]
        for i, r in enumerate(returns):
            wealth.append((2021 + i, round(wealth[-1][1] * (1 + r / 10000))))
        metrics = compute_metrics(wealth, returns, risk_free_bps=risk_free)
        assert metrics["sharpe_x100"] is None
        assert metrics["metric_notes"]["sharpe_x100"] == NOTE_NO_DISPERSION
        assert "Rundung" in NOTE_NO_DISPERSION and "nicht messbar" in NOTE_NO_DISPERSION


# ---------------------------------------------------------------------------
# A1201c-05: TE nach Gebuehren im nicht gleichwertigen Vergleich
# ---------------------------------------------------------------------------
def test_one_percent_fee_alone_creates_a_net_tracking_error_of_26_bp():
    """Pruefer-Rechnung: Strategie brutto = Benchmark brutto, g = +25/-30/+18/-12/+30 %,
    f = 1 %: Stichproben-Std. der Netto-Differenzen 25.98 bp (Fraction), brutto 0."""
    from core.backtest_relative import compute_relative_metrics

    growth = [Fraction(25, 100), Fraction(-30, 100), Fraction(18, 100), Fraction(-12, 100), Fraction(30, 100)]
    fee = Fraction(1, 100)
    net = [(1 + g) * (1 - fee) - 1 for g in growth]
    diffs = [(n - g) * 10000 for n, g in zip(net, growth)]          # = -f (1 + g), in bp
    mean = sum(diffs, Fraction(0)) / len(diffs)
    var = sum(((d - mean) ** 2 for d in diffs), Fraction(0)) / (len(diffs) - 1)
    assert 25.97 < math.sqrt(var) < 25.99
    out_net = compute_relative_metrics([float(n * 10000) for n in net], [float(g * 10000) for g in growth], 1)
    out_gross = compute_relative_metrics([float(g * 10000) for g in growth], [float(g * 10000) for g in growth], 1)
    assert out_net["te_bps"] == round(math.sqrt(var)) == 26 and out_gross["te_bps"] == 0


def test_not_equivalent_block_hides_the_net_tracking_error():
    from core.customer_terms import BACKTEST_NOT_EQUIVALENT_TABLE_TEXT
    from services.backtest_strategy import NOT_EQUIVALENT_KEYS, _mark_not_equivalent

    block = _mark_not_equivalent({"te_bps": 26, "ir_x100": 40, "cagr_diff_bps": -100, "active_mean_bps": -100,
                                  "cagr_benchmark_bps": 500, "reason_code": None})
    assert block["te_bps"] is None and "te_bps" in block["not_shown"]["keys"]
    assert set(NOT_EQUIVALENT_KEYS) >= {"te_bps", "ir_x100", "cagr_diff_bps"}
    assert "Tracking Error nach Gebühren nicht ausgewiesen" in " ".join(BACKTEST_NOT_EQUIVALENT_TABLE_TEXT.split())
    assert "Tracking Error nach Gebühren nicht ausgewiesen; Tracking Error vor Gebühren als Risikomass" \
        in BACKTEST_NOT_EQUIVALENT_TABLE_TEXT
