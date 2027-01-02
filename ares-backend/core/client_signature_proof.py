"""Kundenunterschrift auf einem archivierten Dokument -- EINE Nachweisregel.

Reines Blatt (nur Standardbibliothek, kein Datenbank-Import): die Leser bekommen
``rows(sql, params) -> [Mapping]`` (z. B. ``lambda sql, p:
db.execute(text(sql), p).mappings().all()``). Gemeinsam fuer PK-33
(Gebuehrenvereinbarung, #1197) und pk69e (Vertragswortlaut/Strategie,
#1182 ``services.recommendation_release_gate.contract_concluded_for`` /
``strategy_agreed_for``), die damit keine eigene Kopie des SQL halten.

Lehre A1182b/A1197b: eine Unterschrift zaehlt nur fuer die Partei, deren
Zustimmung behauptet wird (der KUNDE), und nur gebunden an den Inhalt. Ein
Dokument belegt die Kundenunterschrift nur, wenn es
* zu genau diesem Mandat gehoert, nicht geloescht ist und einen zulaessigen
  Typ hat (``types``),
* die aktuelle Fassung ist (kein nicht geloeschtes Nachfolgedokument mit
  ``supersedes_id`` = diese Kennung: ein aelterer, ersetzter Vertrag zaehlt nie),
* archivierte Bytes hat und sha256 der dekodierten Bytes = ``checksum_sha256``
  (bei JEDEM Lesen neu gerechnet) und
* entweder **E-Signing**: ``status = 'Unterzeichnet'`` (abgeschlossen),
  ``signed_by_client = 1``, ``signature_client_signed_at`` gesetzt und
  ``signature_client_document_sha256`` (beim Unterschreiben vom Server aus den
  archivierten Bytes gerechnet, A1197c P3-4) = ``checksum_sha256`` -- Bytes und
  Pruefwert nachtraeglich gemeinsam ersetzt zaehlen nie (wie vor Ort
  ``final_document_hash``),
* oder **Vor Ort** (``onsite_signature_evidence`` auf genau dieses Dokument):
  ``signer_role = 'client'``, ``final_document_hash`` = ``displayed_document_hash``
  = ``checksum_sha256`` des Dokuments, ``document_version`` = aktuelle
  ``version`` des Dokuments, ``identity_check_result = 'verified'`` und
  ``id_document_valid = 1``.

Mehrere belegte Kundenunterschriften auf demselben Dokument (A1197c P3-7,
z. B. E-Signing am 10.12. und vor Ort am 15.12.): es zaehlt die **frueheste**.
Grund: ein Dokument mit festem Inhalt (ein Pruefwert) ist mit der ersten
gueltigen Unterschrift der geforderten Partei geschlossen; eine spaetere
Unterschrift auf denselben Bytes bestaetigt, verschiebt den Abschluss aber
nicht (sonst liesse sich das Abschlussdatum durch Nachunterschreiben
nachtraeglich aendern, und Vertrag und Strategie (#1182) saehen andere Tage als
die Gebuehrenvereinbarung). Eine Vier-Augen-Regel gibt es hier nicht (nur der
Kunde ist gefordert). ``client_signatures`` liefert alle, frueheste zuerst;
``client_signed_document`` nennt die frueheste und zusaetzlich
``client_signed_days`` (alle belegten Tage) fuer Maske und Meldung.

pk69h (A1182e P2-3/P3-2), zwei weitere Bedingungen derselben Regel:
* **eindeutige Kette:** das Dokument ist der EINZIGE Kopf seines Typs
  (``chain_heads``: archivierte, nicht geloeschte Fassungen ohne nicht
  geloeschten Nachfolger). Zwei Koepfe (gleichzeitiger Erstabruf, geloeschte
  Mittelfassung) -> kein Nachweis dieses Typs, bis die Kette aufgeloest ist
  (fail-closed; Beziehungen vor jedem Filtern, Lehre A1197).
* **Mandatstyp:** ``mandate_type`` (kanonischer AKTUELLER Mandatstyp des
  Mandats) ist Pflicht; ein Dokument zaehlt nur, wenn sein gespeicherter Typ
  ``mandate_type_of(content, title)`` (``content`` = geparstes
  ``content_json``) genau gleich ist. Nach einem Wechsel des Mandatstyps ist
  ein Vertrag des alten Typs kein Nachweis mehr; ein leerer aktueller oder
  nicht erkennbarer gespeicherter Typ zaehlt nie.

Signaturen (stabil, fuer beide PRs):
* ``client_signed_at(rows, mandate_id, types, *, doc_filter="", **params) -> str | None``
  frueheste belegte Kundenunterschrift (UTC-Zeitstempel wie gespeichert).
  ``doc_filter``: weitere Bindung als SQL-Fragment ueber den Alias ``cd``
  (z. B. ``" AND cd.id = :doc"`` oder die Strategie-Bindung von pk69e), seine
  Parameter in ``params``. Ersetzt pk69e ``_client_signed_at(db, ...)`` 1:1
  (``rows`` statt ``db``).
* ``chain_heads(rows, mandate_id, types) -> dict[str, list[str]]`` Koepfe je Typ.
* Alle Leser verlangen zusaetzlich die Pflicht-Keywords ``mandate_type`` und
  ``mandate_type_of`` (OHNE Vorgabe: wer die Typbindung vergisst, bekommt einen
  TypeError statt still die ungebundene Regel, fail-closed). Typunabhaengig
  zaehlt nur, wer ausdruecklich ``mandate_type=ANY_MANDATE_TYPE`` uebergibt
  (dann ``mandate_type_of=None``) -- nur an begruendeten Stellen, die der
  Waechter ``tests/test_pk69h_proof_chain_and_mandate_type.py`` auflistet.
* ``client_signatures(rows, mandate_id, types, *, doc_filter="", **params) -> list[dict]``
  alle belegten Unterschriften (``document_id``, ``signed_at``, ``signed_day``,
  ``channel`` = ``e_signing``/``onsite``, ``document_type``, ``title``,
  ``checksum_sha256``), frueheste zuerst.
* ``client_signed_document(rows, mandate_id, document_id, *, types) -> dict | None``
  das Dokument mit ``client_signed_at`` und ``client_signed_day`` (Kalendertag
  Europe/Zurich, frueheste Unterschrift) und ``client_signed_days``, sonst None.
* ``client_signed_documents(rows, mandate_id, *, types) -> list[dict]`` (Auswahl).
* ``archived_bytes_sha256(pdf_base64) -> str | None``, ``zurich_day(ts) -> str | None``.

Nachweisfunktionen werden in Tests nie weggepatcht (echte Zeilen).
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Callable, Optional

__all__ = ["ANY_MANDATE_TYPE", "CHAIN_HEADS_SQL", "CLIENT_SIGNATURES_SQL", "CURRENT_DOCUMENT_FILTER", "ONE_DOCUMENT_FILTER",
           "archived_bytes_sha256", "chain_heads", "client_signatures", "client_signed_at", "client_signed_document", "client_signed_documents",
           "expand_in_types", "zurich_day"]

# Sentinel: ausdruecklich typunabhaengig zaehlen (nur Dokumenttypen ohne
# Mandatstyp, z. B. ein Strategie-Dokument, das selbst an den typgebundenen
# Vertragsabschluss gebunden ist). Nie eine Vorgabe.
# pk69i (A1182f P3-15): ein eigenes Klassenobjekt (Identitaet, ``is``), kein
# Text -- ein zusammengesetzter oder abgeschriebener String ist nie der
# Sentinel, sondern ein (unbekannter) Mandatstyp und zaehlt typgebunden.
# Reines Blatt: eine Klassendefinition fuehrt beim Import keinen Aufruf aus.
class ANY_MANDATE_TYPE:  # noqa: N801 - Sentinel, Name wie bisher
    """Sentinel «typunabhaengig» (nur ueber die Waechter-Allowlist)."""

    __slots__ = ()

# Ein Dokument ist aktuell, solange kein nicht geloeschtes Nachfolgedokument es ersetzt.
CURRENT_DOCUMENT_FILTER = (
    " AND NOT EXISTS (SELECT 1 FROM contract_documents nx WHERE nx.supersedes_id = cd.id"
    " AND nx.deleted_at IS NULL)"
)
ONE_DOCUMENT_FILTER = " AND cd.id = :doc"
CLIENT_SIGNATURES_SQL = (
    "SELECT t.channel, t.signed_at, cd.id AS document_id, cd.document_type, cd.title, cd.checksum_sha256,"
    " cd.pdf_base64, cd.content_json FROM ("
    " SELECT 'e_signing' AS channel, cd.id AS doc_id, cd.signature_client_signed_at AS signed_at"
    " FROM contract_documents cd"
    " WHERE cd.mandate_id = :mid AND cd.deleted_at IS NULL AND cd.document_type IN :types"
    " AND cd.status = 'Unterzeichnet' AND cd.signed_by_client = 1"
    " AND cd.signature_client_signed_at IS NOT NULL"
    " AND cd.signature_client_document_sha256 = cd.checksum_sha256{current}{doc_filter}"
    " UNION ALL"
    " SELECT 'onsite' AS channel, cd.id AS doc_id, ev.signed_at AS signed_at"
    " FROM onsite_signature_evidence ev"
    " JOIN contract_documents cd ON cd.id = ev.document_id AND cd.mandate_id = ev.mandate_id"
    " WHERE ev.mandate_id = :mid AND ev.signer_role = 'client' AND ev.signed_at IS NOT NULL"
    " AND ev.final_document_hash = cd.checksum_sha256 AND ev.displayed_document_hash = cd.checksum_sha256"
    " AND ev.document_version = cd.version AND ev.identity_check_result = 'verified'"
    " AND ev.id_document_valid = 1"
    " AND cd.deleted_at IS NULL AND cd.document_type IN :types{current}{doc_filter}"
    ") t JOIN contract_documents cd ON cd.id = t.doc_id"
    " WHERE cd.pdf_base64 IS NOT NULL AND cd.checksum_sha256 IS NOT NULL"
    " ORDER BY t.signed_at, cd.id"
)
# Koepfe einer Kette: archivierte, nicht geloeschte Fassungen ohne nicht geloeschten Nachfolger.
CHAIN_HEADS_SQL = (
    "SELECT cd.id, cd.document_type FROM contract_documents cd WHERE cd.mandate_id = :mid"
    " AND cd.deleted_at IS NULL AND cd.pdf_base64 IS NOT NULL AND cd.document_type IN :types{current}"
    " ORDER BY cd.document_type, cd.id"
)
DOCUMENT_IDS_SQL = (
    "SELECT cd.id FROM contract_documents cd WHERE cd.mandate_id = :mid AND cd.deleted_at IS NULL"
    " AND cd.document_type IN :types{current} ORDER BY cd.created_at DESC, cd.id"
)
_DAYS_IN_MONTH = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def expand_in_types(sql: str, types: Any) -> tuple[str, dict[str, str]]:
    """``IN :types`` -> ``IN (:type_0, ...)`` mit Parametern (gleiche Bedeutung
    wie ein expandierender Parameter, ohne Datenbank-Import im Blatt)."""
    names = sorted(str(t) for t in types)
    params = {f"type_{i}": name for i, name in enumerate(names)}
    return sql.replace(":types", "(" + ", ".join(f":{k}" for k in params) + ")"), params


def iso_day(value: Any) -> str | None:
    """JJJJ-MM-TT pruefen; ungueltig -> None."""
    if not isinstance(value, str) or len(value) != 10 or value[4] != "-" or value[7] != "-":
        return None
    y, m, d = value[:4], value[5:7], value[8:]
    if not (y.isdigit() and m.isdigit() and d.isdigit()):
        return None
    year, month, day = int(y), int(m), int(d)
    if not 1 <= month <= 12 or year < 1900:
        return None
    return value if 1 <= day <= _days_in_month(year, month) else None


_B64_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
# = {ch: index for index, ch in enumerate(_B64_ALPHABET)} (Literal: Blatt ohne Aufruf beim Import; Test)
_B64_VALUES = {"A": 0, "B": 1, "C": 2, "D": 3, "E": 4, "F": 5, "G": 6, "H": 7, "I": 8, "J": 9, "K": 10,
    "L": 11, "M": 12, "N": 13, "O": 14, "P": 15, "Q": 16, "R": 17, "S": 18, "T": 19, "U": 20, "V": 21,
    "W": 22, "X": 23, "Y": 24, "Z": 25, "a": 26, "b": 27, "c": 28, "d": 29, "e": 30, "f": 31, "g": 32,
    "h": 33, "i": 34, "j": 35, "k": 36, "l": 37, "m": 38, "n": 39, "o": 40, "p": 41, "q": 42, "r": 43,
    "s": 44, "t": 45, "u": 46, "v": 47, "w": 48, "x": 49, "y": 50, "z": 51, "0": 52, "1": 53, "2": 54,
    "3": 55, "4": 56, "5": 57, "6": 58, "7": 59, "8": 60, "9": 61, "+": 62, "/": 63}
_ARCHIVE_SHA256_CACHE = {}  # type: ignore[var-annotated]
_ARCHIVE_SHA256_CACHE_MAX = 256


def _strict_b64decode(text: str) -> bytes | None:
    """Base64 streng dekodiert (Laenge Vielfaches von 4, nur Alphabet, Auffuellung
    hoechstens 2 Zeichen am Ende), sonst None."""
    if len(text) % 4:
        return None
    body = text.rstrip("=")
    if len(text) - len(body) > 2:
        return None
    values = _B64_VALUES
    full = len(body) - len(body) % 4
    out = bytearray()
    try:
        for i in range(0, full, 4):
            v = (values[body[i]] << 18) | (values[body[i + 1]] << 12) | (values[body[i + 2]] << 6) | values[body[i + 3]]
            out += v.to_bytes(3, "big")
        rest = body[full:]
        if len(rest) == 1:
            return None
        if rest:
            v = 0
            for ch in rest:
                v = (v << 6) | values[ch]
            out += (v >> 4).to_bytes(1, "big") if len(rest) == 2 else (v >> 2).to_bytes(2, "big")
    except KeyError:
        return None
    return bytes(out)


def archived_bytes_sha256(pdf_base64: Any) -> str | None:
    """SHA-256 der archivierten Bytes (``contract_documents.pdf_base64``), vom
    Server gerechnet, nie eingetippt; leer oder ungueltig -> None. Zwischenspeicher
    je Pruefwert des Base64-Texts selbst (jede Aenderung der Bytes ist ein neuer
    Schluessel)."""
    if not isinstance(pdf_base64, str) or not pdf_base64:
        return None
    key = hashlib.sha256(pdf_base64.encode("utf-8")).hexdigest()
    if key in _ARCHIVE_SHA256_CACHE:
        return _ARCHIVE_SHA256_CACHE[key]
    raw = _strict_b64decode(pdf_base64)
    value = hashlib.sha256(raw).hexdigest() if raw else None
    if len(_ARCHIVE_SHA256_CACHE) >= _ARCHIVE_SHA256_CACHE_MAX:
        _ARCHIVE_SHA256_CACHE.clear()
    _ARCHIVE_SHA256_CACHE[key] = value
    return value


def _days_in_month(year: int, month: int) -> int:
    leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
    return 29 if month == 2 and leap else _DAYS_IN_MONTH[month - 1]


def _weekday(year: int, month: int, day: int) -> int:
    """Wochentag (0 = Sonntag, Sakamoto)."""
    offsets = (0, 3, 2, 5, 0, 3, 5, 1, 4, 6, 2, 4)
    y = year - 1 if month < 3 else year
    return (y + y // 4 - y // 100 + y // 400 + offsets[month - 1] + day) % 7


def _last_sunday(year: int, month: int) -> int:
    last = _days_in_month(year, month)
    return last - _weekday(year, month, last)


def _shift_minutes(fields: tuple[int, int, int, int, int], minutes: int) -> tuple[int, int, int, int, int]:
    """(Jahr, Monat, Tag, Stunde, Minute) um ``minutes`` verschoben (Kalender exakt)."""
    year, month, day, hour, minute = fields
    total = hour * 60 + minute + minutes
    day_shift, rest = divmod(total, 1440)
    hour, minute = divmod(rest, 60)
    while day_shift > 0:
        day_shift -= 1
        day += 1
        if day > _days_in_month(year, month):
            day, month = 1, month + 1
            if month > 12:
                month, year = 1, year + 1
    while day_shift < 0:
        day_shift += 1
        day -= 1
        if day < 1:
            month -= 1
            if month < 1:
                month, year = 12, year - 1
            day = _days_in_month(year, month)
    return year, month, day, hour, minute


def _utc_fields(timestamp: Any) -> tuple[int, int, int, int, int] | None:
    """``JJJJ-MM-TTTHH:MM[:SS[.f]][Z|+HH:MM|-HH:MM]`` (ohne Zone = UTC) als UTC-Felder."""
    text = str(timestamp or "").strip()
    day = iso_day(text[:10])
    if day is None or len(text) < 16 or text[10] not in "T " or text[13] != ":" \
            or not (text[11:13].isdigit() and text[14:16].isdigit()):
        return None
    hour, minute = int(text[11:13]), int(text[14:16])
    if hour > 23 or minute > 59:
        return None
    rest = text[16:]
    if rest[:1] == ":":
        if len(rest) < 3 or not rest[1:3].isdigit() or int(rest[1:3]) > 59:
            return None
        rest = rest[3:]
        if rest[:1] == ".":
            digits = len(rest) - len(rest[1:].lstrip("0123456789"))
            if digits < 2:
                return None
            rest = rest[digits:]
    offset = 0
    if rest in ("Z", ""):
        offset = 0
    elif len(rest) == 6 and rest[0] in "+-" and rest[3] == ":" and rest[1:3].isdigit() and rest[4:6].isdigit():
        offset = (int(rest[1:3]) * 60 + int(rest[4:6])) * (1 if rest[0] == "+" else -1)
    else:
        return None
    return _shift_minutes((int(day[:4]), int(day[5:7]), int(day[8:10]), hour, minute), -offset)


def zurich_day(timestamp: Any) -> str | None:
    """Kalendertag Europe/Zurich (ISO) eines Zeitpunkts; nie ``[:10]`` auf UTC
    (Lehre A1197b): ``2026-12-20T23:30:00Z`` ist der 21.12.2026. Ungueltig -> None."""
    utc = _utc_fields(timestamp)
    if utc is None:
        return None
    year = utc[0]
    start = (year, 3, _last_sunday(year, 3), 1, 0)
    end = (year, 10, _last_sunday(year, 10), 1, 0)
    local = _shift_minutes(utc, 120 if start <= utc < end else 60)
    return f"{local[0]:04d}-{local[1]:02d}-{local[2]:02d}"


def chain_heads(rows: Any, mandate_id: Any, types: Any) -> dict[str, list[str]]:
    """Koepfe der Fassungskette je Dokumenttyp (Regel oben); genau einer ist eindeutig."""
    if not mandate_id:
        return {}
    sql, type_params = expand_in_types(CHAIN_HEADS_SQL.format(current=CURRENT_DOCUMENT_FILTER), types)
    heads: dict[str, list[str]] = {}
    for row in rows(sql, {"mid": str(mandate_id), **type_params}) or ():
        heads.setdefault(str(row["document_type"]), []).append(str(row["id"]))
    return heads


def _content(value: Any) -> dict[str, Any]:
    try:
        parsed = json.loads(value) if value else {}
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _check_binding(mandate_type: Any, mandate_type_of: Any) -> None:
    if mandate_type is ANY_MANDATE_TYPE:
        if mandate_type_of is not None:
            raise ValueError("ANY_MANDATE_TYPE ohne mandate_type_of")
        return
    if mandate_type is not None and not isinstance(mandate_type, str):
        raise TypeError("mandate_type: kanonischer Mandatstyp (str) oder ANY_MANDATE_TYPE")
    if mandate_type_of is None:
        raise ValueError("mandate_type ohne mandate_type_of")


def _type_bound(row: Any, mandate_type: Any,
                mandate_type_of: Optional[Callable[[dict, Any], Optional[str]]]) -> bool:
    if mandate_type is ANY_MANDATE_TYPE:
        return True
    return bool(mandate_type) and mandate_type_of(_content(row["content_json"]), row["title"]) == mandate_type


def client_signatures(rows: Any, mandate_id: Any, types: Any, *, doc_filter: str = "",
                      mandate_type: Any, mandate_type_of: Optional[Callable[[dict, Any], Optional[str]]],
                      **params: Any) -> list[dict[str, Any]]:
    """Alle belegten Kundenunterschriften (Regel oben), frueheste zuerst; die
    Bytes jedes Dokuments werden neu geprueft, die Kette und (mit
    ``mandate_type``) der Mandatstyp ebenso."""
    _check_binding(mandate_type, mandate_type_of)
    if not mandate_id:
        return []
    sql, type_params = expand_in_types(
        CLIENT_SIGNATURES_SQL.format(current=CURRENT_DOCUMENT_FILTER, doc_filter=doc_filter), types)
    found = rows(sql, {"mid": str(mandate_id), **type_params, **params}) or ()
    if not found:
        return []
    heads = chain_heads(rows, mandate_id, types)
    out = []
    for row in found:
        checksum = row["checksum_sha256"]
        day = zurich_day(row["signed_at"])
        if not checksum or day is None or archived_bytes_sha256(row["pdf_base64"]) != checksum:
            continue
        if heads.get(str(row["document_type"])) != [str(row["document_id"])]:
            continue  # mehrdeutige Kette (oder kein Kopf): kein Nachweis
        if not _type_bound(row, mandate_type, mandate_type_of):
            continue
        out.append({"document_id": str(row["document_id"]), "signed_at": str(row["signed_at"]), "signed_day": day,
                    "channel": str(row["channel"]), "document_type": str(row["document_type"]),
                    "title": str(row["title"] or ""), "checksum_sha256": str(checksum)})
    return out


def client_signed_at(rows: Any, mandate_id: Any, types: Any, *, doc_filter: str = "",
                     mandate_type: Any, mandate_type_of: Optional[Callable[[dict, Any], Optional[str]]],
                     **params: Any) -> str | None:
    """Frueheste belegte Kundenunterschrift (UTC-Zeitstempel), sonst None."""
    found = client_signatures(rows, mandate_id, types, doc_filter=doc_filter, mandate_type=mandate_type,
                              mandate_type_of=mandate_type_of, **params)
    return found[0]["signed_at"] if found else None


def client_signed_document(rows: Any, mandate_id: Any, document_id: Any, *, types: Any, mandate_type: Any,
                           mandate_type_of: Optional[Callable[[dict, Any], Optional[str]]],
                           ) -> dict[str, Any] | None:
    """Das Dokument ``document_id`` dieses Mandats mit belegter Kundenunterschrift
    (``client_signed_at``, ``client_signed_day`` Europe/Zurich), sonst None."""
    _check_binding(mandate_type, mandate_type_of)
    if not mandate_id or not document_id:
        return None
    found = client_signatures(rows, mandate_id, types, doc_filter=ONE_DOCUMENT_FILTER, doc=str(document_id),
                              mandate_type=mandate_type, mandate_type_of=mandate_type_of)
    if not found:
        return None
    first = found[0]  # A1197c P3-7: die frueheste belegte Unterschrift (Regel oben)
    return {"id": first["document_id"], "document_type": first["document_type"], "title": first["title"],
            "checksum_sha256": first["checksum_sha256"], "client_signed_at": first["signed_at"],
            "client_signed_day": first["signed_day"], "channel": first["channel"],
            "client_signed_days": sorted({f["signed_day"] for f in found})}


def client_signed_documents(rows: Any, mandate_id: Any, *, types: Any, mandate_type: Any,
                            mandate_type_of: Optional[Callable[[dict, Any], Optional[str]]],
                            ) -> list[dict[str, Any]]:
    """Alle aktuellen Dokumente dieses Mandats mit belegter Kundenunterschrift
    (Auswahl in einer Maske), juengste zuerst."""
    _check_binding(mandate_type, mandate_type_of)
    if not mandate_id:
        return []
    sql, type_params = expand_in_types(DOCUMENT_IDS_SQL.format(current=CURRENT_DOCUMENT_FILTER), types)
    out = []
    for row in rows(sql, {"mid": str(mandate_id), **type_params}) or ():
        doc = client_signed_document(rows, mandate_id, row["id"], types=types, mandate_type=mandate_type,
                                     mandate_type_of=mandate_type_of)
        if doc is not None:
            out.append(doc)
    return out
