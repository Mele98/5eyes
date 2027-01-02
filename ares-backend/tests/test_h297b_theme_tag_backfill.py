"""Codex H-297b F9 (zu H-291 3.1): der Boot-Backfill ``theme_tags``
(database.py, ensure_runtime_columns; PostgreSQL: Alembic d7c3e9a2f5b1) gilt
NICHT als wesentliche Produktaenderung und loest deshalb keine Sperre aus.

Entscheid und Begruendung: der Backfill setzt ``theme_tags`` nur, wenn sie
NULL sind, und nur auf den Themen-Key, der sich aus der (freigegebenen,
wesentlichen) Sub-Anlageklasse "Thema X" ohnehin ergibt. Fuer das Screening
ist der Wert damit wirkungsgleich: ``product_theme_keys`` leitet denselben Key
schon aus der Sub-Anlageklasse ab, und ``product_theme_classification_missing``
gilt fuer Themenbausteine auch ohne Tags als klassifiziert. Auch das erneute
Setzen nach einer Leerung auf NULL aendert keine Eignung, keine Empfehlung und
keinen Kundentext. Eine Sperre waere hier eine Sperre ohne Datenaenderung.

Dieser Test pinnt die Wirkungsgleichheit fuer JEDEN Backfill-Eintrag: liefert
ein Eintrag je einen anderen Key als die Sub-Anlageklasse (oder einen
zusaetzlichen), waere der Backfill eine echte, ungepruefte Datenaenderung und
muesste ueber die erneute Freigabe laufen -- dann wird dieser Test rot.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import database
from services.portfolio_engine_payload import (
    THEME_SUB_ASSET_CLASSES,
    product_theme_classification_missing,
    product_theme_keys,
)


def _product(sub_asset_class, theme_tags, product_type="Aktie"):
    return SimpleNamespace(sub_asset_class=sub_asset_class, theme_tags=theme_tags, product_type=product_type,
                           asset_class="Aktien", sector_exposure_json=None)


@pytest.mark.parametrize("sub_asset_class,tags", database.THEME_TAG_BACKFILL)
def test_backfilled_tags_are_derived_from_the_approved_sub_asset_class(sub_asset_class, tags):
    before = _product(sub_asset_class, None)
    after = _product(sub_asset_class, tags)
    assert product_theme_keys(after) == product_theme_keys(before) == frozenset(json.loads(tags))
    screened = set(THEME_SUB_ASSET_CLASSES)
    assert product_theme_classification_missing(before, screened) is False
    assert product_theme_classification_missing(after, screened) is False


def test_theme_tags_stay_material_for_direct_changes():
    """Nur der abgeleitete Backfill ist ausgenommen -- eine Aenderung der Tags
    ueber PUT/Import bleibt wesentlich (Sperre bis zur erneuten Freigabe)."""
    from services.product_eligibility import PRODUCT_DATA_MATERIAL_FIELDS

    assert "theme_tags" in PRODUCT_DATA_MATERIAL_FIELDS
