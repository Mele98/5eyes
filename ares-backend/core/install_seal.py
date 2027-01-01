"""Ein Siegel der Installation (CTO-Entscheid H-389, A1210b-02/05/16).

Stdlib-Blatt ohne Projektkopplung: EINE Regel, mit der Ares Datensaetze
siegelt, die ohne den Installationsschluessel nicht faelschbar sein sollen.
Nutzer heute:

* Freigaberegister der Stress-Modellreihe (``services/stress_model_release.py``,
  Domaene ``ares/stress-model-release/2``) -- der Status steht im Siegel.
* Rechengrundlage einer NAV-Reihe im Backtest (``services/backtest_data.py``,
  Domaene ``ares/fund-series-record/2``).

Siegel = HMAC-SHA256 mit einem aus der Master-KEK abgeleiteten Siegelschluessel
ueber ``Ares\\0<Domaene>\\0<kanonischer Text>``. Den kanonischen Text liefert
der Aufrufer (``core.evidence.canonical_json``); dieses Blatt kennt keine
Projektmodule.

Schluesselrotation: jedes Siegel traegt die Schluessel-ID. Der Schluesselring
enthaelt den aktuellen Schluessel und die ausgemusterten Schluessel, die der
Betrieb noch fuehrt (``tenant_master_kek_retired``). Ein Siegel mit einer ID
im Ring bleibt pruefbar; neue Siegel entstehen immer mit dem aktuellen
Schluessel. Eine ID ausserhalb des Rings ist nicht pruefbar (fail-closed,
``SealKeyUnavailable``) -- nie still gueltig.

Den Schluesselring baut ``services/install_seal_keys.py`` aus der
Konfiguration (eine Quelle der KEK: ``services.tenant_crypto``).
"""
from __future__ import annotations

import hashlib
import hmac
from typing import Iterable, Mapping, NamedTuple, Optional

SEAL_SCHEME = "ares/install-seal/1"
_KEY_LABEL = b"Ares\x00ares/install-seal/key/1\x00"
_KEY_ID_LABEL = b"Ares\x00ares/install-seal/key-id/1\x00"
# Geschlossene Liste der Domaenen: ein Tippfehler siegelt nie in eine fremde.
STRESS_MODEL_RELEASE_DOMAIN = "ares/stress-model-release/2"
FUND_SERIES_RECORD_DOMAIN = "ares/fund-series-record/2"
SEAL_DOMAINS = frozenset({STRESS_MODEL_RELEASE_DOMAIN, FUND_SERIES_RECORD_DOMAIN})


class SealKeyUnavailable(RuntimeError):
    """Kein Schluessel fuer das Siegel (kein aktueller Schluessel bzw. die
    Schluessel-ID steht nicht im Ring) -- fail-closed."""


class SealInvalid(ValueError):
    """Das Siegel passt nicht zum Inhalt."""


class Keyring(NamedTuple):
    """``current_id`` = Schluessel-ID fuer neue Siegel (``None`` = keiner);
    ``keys`` = Schluessel-ID -> Siegelschluessel (aktuell und ausgemustert)."""

    current_id: Optional[str]
    keys: Mapping[str, bytes]


def seal_key(kek: bytes) -> bytes:
    """Siegelschluessel aus der (aufgeloesten) Master-KEK, eigene Domaene."""
    return hmac.new(bytes(kek), _KEY_LABEL, hashlib.sha256).digest()


def seal_key_id(key: bytes) -> str:
    """Oeffentliche Kennung eines Siegelschluessels (16 Hex-Zeichen)."""
    return hmac.new(bytes(key), _KEY_ID_LABEL, hashlib.sha256).hexdigest()[:16]


def keyring(current_kek: Optional[bytes], retired_keks: Iterable[bytes] = ()) -> Keyring:
    """Ring aus aktueller und ausgemusterten KEKs (bereits aufgeloest)."""
    keys: dict[str, bytes] = {}
    for kek in retired_keks:
        key = seal_key(kek)
        keys[seal_key_id(key)] = key
    current_id = None
    if current_kek:
        key = seal_key(current_kek)
        current_id = seal_key_id(key)
        keys[current_id] = key
    return Keyring(current_id, dict(keys))


def _mac(key: bytes, domain: str, canonical_text: str) -> str:
    if domain not in SEAL_DOMAINS:
        raise ValueError(f"Unbekannte Siegeldomaene: {domain!r}")
    if not isinstance(canonical_text, str):
        raise TypeError("Das Siegel braucht den kanonischen Text (str)")
    message = b"Ares\x00" + domain.encode("ascii") + b"\x00" + canonical_text.encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def seal(ring: Keyring, domain: str, canonical_text: str) -> tuple[str, str]:
    """Neues Siegel mit dem aktuellen Schluessel: ``(Schluessel-ID, Siegel)``."""
    if not ring.current_id or ring.current_id not in ring.keys:
        raise SealKeyUnavailable("Kein Installationsschlüssel für das Siegel")
    return ring.current_id, _mac(ring.keys[ring.current_id], domain, canonical_text)


def verify(ring: Keyring, domain: str, canonical_text: str, key_id: object, mac: object) -> None:
    """Prueft ein Siegel. ``SealKeyUnavailable``: Schluessel-ID nicht im Ring;
    ``SealInvalid``: Siegel passt nicht. Nie still gueltig."""
    if not isinstance(key_id, str) or key_id not in ring.keys:
        raise SealKeyUnavailable(
            f"Schlüssel-ID {key_id!r} steht nicht im Schlüsselring der Installation")
    expected = _mac(ring.keys[key_id], domain, canonical_text)
    if not isinstance(mac, str) or not hmac.compare_digest(mac, expected):
        raise SealInvalid("Siegel passt nicht zum Inhalt")


__all__ = [
    "FUND_SERIES_RECORD_DOMAIN",
    "Keyring",
    "SEAL_DOMAINS",
    "SEAL_SCHEME",
    "STRESS_MODEL_RELEASE_DOMAIN",
    "SealInvalid",
    "SealKeyUnavailable",
    "keyring",
    "seal",
    "seal_key",
    "seal_key_id",
    "verify",
]
