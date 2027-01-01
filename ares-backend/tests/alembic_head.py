"""Ein Ort fuer den erwarteten Alembic-Kopf (H-379 A1209, Empfehlung Pruefer).

Gleicher Modulname und gleiche Konstante wie #1205 (A1205b B5,
``tests/alembic_head.py::ALEMBIC_HEAD``): bei der Integration wird nur der
Wert nachgezogen, kein zweiter Mechanismus.

Bisher pinnte jede Testdatei mit Kopfpruefung den Kopf als eigenes Literal (18
Stellen); jede Integration einer neuen Revision kostete 18 Konfliktstellen.
Jetzt steht er nur hier. Die Kette (welche Revision hinter welcher haengt)
pruefen die Revisionsdateien selbst (``down_revision``) und
``test_h357a_observation_identity``.

Stand: a9d4c7e2f5b8 (h357a: Nachmessung) hinter f2a6c9e4b8d1.
"""
from __future__ import annotations

ALEMBIC_HEAD = "a9d4c7e2f5b8"
