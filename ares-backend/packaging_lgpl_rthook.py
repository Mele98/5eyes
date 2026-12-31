"""K-16: PyInstaller-Laufzeit-Hook fuer die LGPL-Bibliotheken der Desktop-EXE.

Die LGPL verlangt, dass die Nutzerin oder der Nutzer die Bibliothek durch eine
geaenderte Fassung ersetzen kann. In einer Ein-Datei-EXE eingebettet waere das
nicht moeglich. ``ares-desktop/scripts/build-backend.js`` bettet die Pakete
unten deshalb NICHT ein (``--exclude-module``), sondern legt sie unveraendert in
den Ordner ``lgpl`` neben ``ares-api.exe``
(``scripts/generate_third_party_notices.py lgpl-export``). Dieser Hook laeuft
vor ``main.py`` und macht genau diese Pakete -- und nur diese -- aus dem Ordner
importierbar.

Bewusst KEIN ``sys.path``-Eintrag: ein Pfadeintrag wuerde jedes beliebige Modul
aus dem Ordner ladbar machen (auch optionale Importe anderer Bibliotheken). Der
Finder beantwortet ausschliesslich die Namen in ``LGPL_TOP_LEVEL``; alles
andere kommt weiterhin nur aus der EXE.

Die Liste muss den ausgelagerten Paketen entsprechen; ``lgpl-export`` bricht
den Build bei einer Abweichung ab, ``tests/test_k16_third_party_notices.py``
prueft sie gegen das Inventar.
"""
import os
import sys
from importlib.machinery import PathFinder

# Importnamen der ausgelagerten Pakete (frozendict, psycopg, psycopg-binary).
LGPL_TOP_LEVEL = ("frozendict", "psycopg", "psycopg_binary")
LGPL_DIR_NAME = "lgpl"


def _canonical(name):
    return str(name or "").replace("-", "_").replace(".", "_").lower()


class LgplExternalFinder:
    """Meta-Path-Finder: nur die LGPL-Pakete, nur aus dem Ordner neben der EXE."""

    def __init__(self, directory):
        self.directory = directory

    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".", 1)[0] not in LGPL_TOP_LEVEL:
            return None
        return PathFinder.find_spec(fullname, [self.directory] if path is None else path, target)

    def find_distributions(self, context=None):
        # importlib.metadata (z. B. psycopg.__version__, Versionspruefung von SQLAlchemy).
        from importlib.metadata import DistributionFinder, MetadataPathFinder
        name = getattr(context, "name", None)
        if name is not None and _canonical(name) not in LGPL_TOP_LEVEL:
            return iter(())
        return MetadataPathFinder.find_distributions(DistributionFinder.Context(name=name, path=[self.directory]))

    def invalidate_caches(self):
        return None


def install(executable=None, meta_path=None):
    """Haengt den Finder ein, wenn der Ordner existiert. Gibt den Finder zurueck (sonst None)."""
    directory = os.path.join(os.path.dirname(os.path.abspath(executable or sys.executable)), LGPL_DIR_NAME)
    if not os.path.isdir(directory):
        return None
    finder = LgplExternalFinder(directory)
    (sys.meta_path if meta_path is None else meta_path).append(finder)
    return finder


if getattr(sys, "frozen", False):
    install()
