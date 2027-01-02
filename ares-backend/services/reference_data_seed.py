"""Referenzdaten beim Start bzw. Deploy anlegen (ein Einstieg fuer main und den Migrator).

d1chf2 (H-354 P2-C): Nach dem Update auf die CHF-Ersatzreihen fehlten in
bestehenden Installationen die Jahresrenditen der Schweizer Anleihen; jedes
CHF-Mandat mit Obligationen war bis zu einem manuellen Backfill gesperrt.
Die Werte stammen aus dem versionierten Referenzpaket
(``config/reference_returns_sbi_aaa_bbb_tr.json``) und brauchen kein Netz --
sie werden deshalb wie die Steuerparameter beim Start (Desktop: ``main``,
Serverprofil: ``scripts/server_migrate.py``) angelegt bzw. auf den
Paketstand gebracht. Marktdatenreihen (Geldmarkt, Immobilien) brauchen einen
Abruf und bleiben beim Backfill «Aus Marktdaten füllen».
"""
from __future__ import annotations

from sqlalchemy.orm import Session

import services.tax.parameters as tax_parameters
from services.market_data.sub_asset_backfill import seed_reference_annual_returns


def seed_reference_data(db: Session) -> dict:
    """Steuerparameter (fehlende Saetze) und Jahresrenditen aus dem
    Referenzpaket; Rueckgabe je Teil (ohne Commit, der Aufrufer committet)."""
    tax = tax_parameters.seed_default_tax_parameter_sets(db)
    annual = seed_reference_annual_returns(db)
    return {"tax_parameter_sets": tax, "reference_annual_returns": annual}
