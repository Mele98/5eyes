"""H-306 (Hinweis AUD-BT): Admin-PUT /annual-returns aenderte Waehrung und
Renditebasis einer Jahresrendite ohne Audit-Eintrag.

Beide Felder bestimmen, wie der Backtest die Reihe ausweist (Waehrung,
Gesamt- oder Kursrendite). Der Audit-Trail hielt nur return_bps fest; ein
Wechsel von CHF auf EUR oder von TR auf PR bei gleichem Wert war nicht
nachvollziehbar. Jetzt: je geaendertem Feld ein Eintrag mit altem und neuem
Wert (bestehendes log()-Muster).
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from main import app  # noqa: E402
from models.review import AuditLog  # noqa: E402
from test_optimizer_shadow_mode import session_factory  # noqa: E402,F401
from test_system_admin_audit_trail import _client  # noqa: E402


def _rows(session_factory, record_id: str, field: str):
    with session_factory() as s:
        return [
            (r.action, r.old_value, r.new_value)
            for r in s.query(AuditLog)
            .filter(AuditLog.record_id == record_id, AuditLog.field_name == field)
            .order_by(AuditLog.sequence)
            .all()
        ]


def test_currency_and_basis_changes_are_audited(session_factory):
    url = "/admin/system/annual-returns/2015/Aktien"
    try:
        with _client(session_factory) as client:
            assert client.put(url, json={"return_bps": 700, "return_currency": "CHF",
                                         "return_basis": "TR"}).status_code == 200
            # Gleicher Wert, andere Waehrung und Basis.
            assert client.put(url, json={"return_bps": 700, "return_currency": "EUR",
                                         "return_basis": "PR"}).status_code == 200
            # Unveraenderte Provenienz: kein zusaetzlicher Eintrag.
            assert client.put(url, json={"return_bps": 710, "return_currency": "EUR",
                                         "return_basis": "PR"}).status_code == 200
    finally:
        app.dependency_overrides.clear()

    assert _rows(session_factory, "2015-Aktien", "return_currency") == [
        ("CREATE", None, "CHF"), ("UPDATE", "CHF", "EUR")]
    assert _rows(session_factory, "2015-Aktien", "return_basis") == [
        ("CREATE", None, "TR"), ("UPDATE", "TR", "PR")]
    assert [r[2] for r in _rows(session_factory, "2015-Aktien", "return_bps")] == ["700", "700", "710"]
