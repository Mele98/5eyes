"""Zentrale Erzeugung der ReportLab-Dokumentvorlage (alle Ares-PDFs).

``invariant=1`` MUSS an der Vorlage stehen: ``BaseDocTemplate.build`` reicht
beim Anlegen des Canvas ``invariant=self.invariant`` durch und ueberschreibt
damit jedes ``canvasmaker=partial(Canvas, invariant=1)``. Die Vorlage hat als
Standard ``None`` und faellt dann auf ``rl_config.invariant`` (= 0) zurueck --
jedes PDF trug echte ``/CreationDate``, ``/ModDate`` und ``/ID``, zwei
Renderings desselben Inhalts waren byte-verschieden und die Pruefsumme im
Dokumentenarchiv (``checksum_sha256``) wurde nie gleich.

``invariant=1`` betrifft nur unsichtbare Metadaten. Der sichtbare Fuss
(``Erzeugt: JJJJ-MM-TT HH:MM``) bleibt die echte Erstellzeit.

Jede Stelle, die ein PDF baut, geht ueber :func:`make_doc_template`
(Waechter: ``tests/test_pdf_invariant_metadata.py``).
"""
from __future__ import annotations

from reportlab.platypus import SimpleDocTemplate


def make_doc_template(filename, **kwargs) -> SimpleDocTemplate:
    """``SimpleDocTemplate`` mit festem ``invariant=1`` (nicht ueberschreibbar)."""
    if "invariant" in kwargs:
        raise TypeError("invariant wird zentral gesetzt (services/pdf/doc_template.py)")
    return SimpleDocTemplate(filename, invariant=1, **kwargs)
