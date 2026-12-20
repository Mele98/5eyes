"""UX-08 (Oberflaechencheck 13.12.2026): Quelltext-Vertraege. Browserlauf:
``test_livetest_ux08_wealth_one_add_entry.py``."""
from __future__ import annotations

from tests.monolith_source import FRONTEND_DIR, read_monolith_bundle

HUD = (FRONTEND_DIR / "hud-calm.js").read_text(encoding="utf-8")


def test_plain_terms_instead_of_holistic_rest():
    bundle = read_monolith_bundle()
    assert "Holistischer Rest" not in bundle and "holistischer Überblick" not in bundle
    assert "buildStatCard('Vermögen ausserhalb der Beratung'," in bundle


def test_one_add_entry_on_wealth_page_and_short_view_label():
    assert "page.id === 'page-vg'" in HUD and "'.pad .card > .chd button[x-click]'" in HUD
    assert "MODE_SHORT = { Wealthmanagement: 'Wealth' }" in HUD
    assert "(max-width:1180px)" in HUD  # gleiche Grenze wie der Kompaktmodus in mandate-view.js
    # zugaenglicher Name bleibt vollstaendig (Monolith setzt aria-label = title)
    assert "btn.setAttribute('aria-label',btn.title);" in read_monolith_bundle()
