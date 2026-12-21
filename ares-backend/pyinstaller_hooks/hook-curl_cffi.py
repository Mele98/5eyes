"""H-292: PyInstaller-Hook fuer curl_cffi (Pflicht fuer yfinance >= 1.0).

Das Windows-Wheel ist mit delvewheel repariert: die native
libcurl-impersonate-DLL liegt in ``curl_cffi.libs`` NEBEN dem Paket und wird
von ``curl_cffi/__init__.py`` per ``os.add_dll_directory`` geladen. Die
statische Analyse von PyInstaller sieht dieses Verzeichnis nicht; ohne die DLL
scheitert ``import curl_cffi`` in der EXE, und yfinance faellt STILL auf plain
requests zurueck (Yahoo: "Too Many Requests", alle Kurse leer).
Belegt im Artefakt durch ``ares-api.exe --self-test-imports``
(packaging_selftest.RUNTIME_MODULES enthaelt ``curl_cffi.requests``).
"""
from PyInstaller.utils.hooks import collect_delvewheel_libs_directory, collect_submodules

hiddenimports = collect_submodules("curl_cffi")
datas, binaries = collect_delvewheel_libs_directory("curl_cffi")
