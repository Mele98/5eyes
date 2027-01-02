"""Einmaliger Nachtrag des Symbols von Altzeilen der Tagesreihen (H-394 A1209c-04).

Backtest und Benchmark pruefen das Symbol jeder Kurszeile
(``backtest_data._symbol_mismatch``). Eine Altzeile (ohne Anbieter oder Basis,
vor H-328) ohne Symbol gilt nur, wenn ihr Stammsatz -- die Systemquelle der Reihe
(``backfill:<Symbol>``, ``backfill:<Anbieter>:<Symbol>``, ``daily:<Symbol>``)
-- das Symbol eindeutig vorgibt (``return_provenance.row_series_symbol``).
Diese Revision traegt genau dieses Symbol in ``asset_class_price_history.symbol``
ein; jede andere NULL-Zeile bleibt NULL und gilt als «Herkunft unbelegt»
(der Leser sperrt die Reihe mit Grund). Belegte Zeilen (Anbieter und Basis
gesetzt) ohne Symbol bleiben unberuehrt -- sie sind ein Befund (H-343), kein
Altbestand. Vorhandene Symbole werden nie ueberschrieben. Idempotent.

``price_history`` (Produktkurse) liest weder der Backtest noch der Benchmark;
ihr Stammsatz (Nachschlagesymbol je Anbieter) kann sich seit dem Abruf
geaendert haben und belegt eine Altzeile deshalb nicht -- kein Nachtrag.

Regel eingefroren (keine App-Importe, wie c5a8e3f2b7d4); Paritaet zu
``return_provenance.series_source_symbol`` per Test
(tests/test_h394_a1209c_herkunft.py). Downgrade: ohne Wirkung (der Nachtrag
ist aus der Quelle abgeleitet; welche Zeilen vorher NULL waren, ist nicht
gespeichert und fuer keinen Leser von Bedeutung).

Linearisierung: haengt an ``a9d4c7e2f5b8`` (Kopf von #1209); bei der
Integration mit #1200/#1197/#1205 rueckt sie mit a9d4 in der Zielkette mit
(f2a6 -> a9d4 -> c7e2 -> ...).

Revision ID: c7e2a9f4d1b6
Revises: a9d4c7e2f5b8
Create Date: 2027-01-02
"""
from __future__ import annotations

from typing import Optional, Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "c7e2a9f4d1b6"
down_revision: Union[str, Sequence[str], None] = "a9d4c7e2f5b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_DAILY = "daily:"
_BACKFILL = "backfill:"
_SUFFIXES = (":price_return", ":yield_accrual")


def source_row_symbol(source) -> Optional[str]:
    """Eingefroren: ``return_provenance.series_source_symbol`` (Stand H-394)."""
    text = str(source or "").strip()
    if text.startswith(_DAILY):
        return text[len(_DAILY):] or None
    if not text.startswith(_BACKFILL):
        return None
    rest = text[len(_BACKFILL):]
    for suffix in _SUFFIXES:
        if rest.endswith(suffix):
            rest = rest[: -len(suffix)]
    rest = rest.partition("+div_estimate_")[0]
    provider, sep, symbol = rest.partition(":")
    return (symbol or None) if sep else (provider or None)


def upgrade() -> None:
    if op.get_context().as_sql:
        return  # Datennachtrag braucht den Online-Lauf (Quellen lesen)
    conn = op.get_bind()
    sources = [row[0] for row in conn.execute(sa.text(
        "SELECT DISTINCT source FROM asset_class_price_history WHERE symbol IS NULL AND source IS NOT NULL "
        "AND (provider IS NULL OR return_basis IS NULL)"))]
    for source in sorted(sources):
        symbol = source_row_symbol(source)
        if symbol is None:
            continue
        conn.execute(sa.text(
            "UPDATE asset_class_price_history SET symbol = :symbol WHERE symbol IS NULL AND source = :source "
            "AND (provider IS NULL OR return_basis IS NULL)"),
            {"symbol": symbol, "source": source})


def downgrade() -> None:
    pass
