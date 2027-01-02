"""pk69h (A1182e P2-3/P3-2): Nachweisregel ``core.client_signature_proof``.

* Eindeutige Kette: ein Dokument zaehlt nur als EINZIGER Kopf seines Typs.
  Zwei Koepfe (gleichzeitiger Erstabruf, geloeschte Mittelfassung) -> kein
  Nachweis, bis die Kette aufgeloest ist.
* Mandatstyp: mit ``mandate_type`` zaehlt ein Vertrag nur, wenn sein
  gespeicherter Typ genau der aktuelle ist.

Echte Zeilen (eigene SQLite-Datei), nichts weggepatcht; nur Modelle und das
Blatt, damit die Datei mit dem Blatt per cherry-pick auf #1197 passt.
"""
from __future__ import annotations

import json

import pytest

from core import client_signature_proof as proof
from tests.test_client_signature_proof import ANY, MANDATE, SIGNED_AT, TYPES, _doc, _rows, session  # noqa: F401


def _type_of(content, title):
    return content.get("mandate_type") or None


def _signed_at(s, **kw):
    return proof.client_signed_at(_rows(s), MANDATE, TYPES, **(kw or ANY))


def test_single_head_counts_and_a_second_head_removes_the_evidence(session):  # noqa: F811
    first = _doc(session)
    assert _signed_at(session) == SIGNED_AT
    assert proof.chain_heads(_rows(session), MANDATE, TYPES) == {"Beratungsvertrag": [first.id]}
    twin = _doc(session, raw=b"%PDF-1.4 Zwilling", esigned=False)  # zweiter Kopf (Wettlauf)
    assert sorted(proof.chain_heads(_rows(session), MANDATE, TYPES)["Beratungsvertrag"]) == sorted([first.id, twin.id])
    assert _signed_at(session) is None
    assert proof.client_signed_document(_rows(session), MANDATE, first.id, types=TYPES, **ANY) is None
    assert proof.client_signed_documents(_rows(session), MANDATE, types=TYPES, **ANY) == []


def test_resolved_chain_counts_again(session):  # noqa: F811
    first = _doc(session)
    twin = _doc(session, raw=b"%PDF-1.4 Zwilling", esigned=False)
    assert _signed_at(session) is None
    twin.deleted_at = "2027-01-02T10:00:00.000Z"  # Aufloesung (Admin-Werkzeug)
    session.flush()
    assert _signed_at(session) == SIGNED_AT
    assert proof.client_signed_document(_rows(session), MANDATE, first.id, types=TYPES, **ANY)["id"] == first.id


def test_deleted_middle_version_makes_the_chain_ambiguous(session):  # noqa: F811
    v1 = _doc(session, raw=b"%PDF-1.4 v1", esigned=False, version=1)
    v2 = _doc(session, raw=b"%PDF-1.4 v2", esigned=False, version=2, supersedes_id=v1.id)
    v3 = _doc(session, raw=b"%PDF-1.4 v3", version=3, supersedes_id=v2.id)
    assert _signed_at(session) == SIGNED_AT
    v2.deleted_at = "2027-01-02T10:00:00.000Z"
    session.flush()
    assert sorted(proof.chain_heads(_rows(session), MANDATE, TYPES)["Beratungsvertrag"]) == sorted([v1.id, v3.id])
    assert _signed_at(session) is None


def test_form_rows_without_bytes_are_no_heads(session):  # noqa: F811
    _doc(session)
    _doc(session, raw=None, esigned=False, checksum_sha256=None)  # Formularvertrag
    assert _signed_at(session) == SIGNED_AT


def test_other_types_do_not_make_the_contract_ambiguous(session):  # noqa: F811
    _doc(session)
    _doc(session, raw=b"%PDF-1.4 Strategie", esigned=False, document_type="Anlagestrategie")
    assert _signed_at(session) == SIGNED_AT


@pytest.mark.parametrize("stored,current,counts", [
    pytest.param("anlageberatung", "anlageberatung", True, id="gleich"),
    pytest.param("anlageberatung", "vermoegensverwaltung", False, id="gewechselt"),
    pytest.param(None, "anlageberatung", False, id="gespeichert-unbekannt"),
    pytest.param("anlageberatung", "", False, id="aktuell-leer"),
])
def test_contract_counts_only_for_its_mandate_type(session, stored, current, counts):  # noqa: F811
    content = json.dumps({"mandate_type": stored}) if stored else None
    doc = _doc(session, content_json=content)
    kw = {"mandate_type": current, "mandate_type_of": _type_of}
    assert (_signed_at(session, **kw) == SIGNED_AT) is counts
    assert (proof.client_signed_document(_rows(session), MANDATE, doc.id, types=TYPES, **kw) is not None) is counts
    assert bool(proof.client_signed_documents(_rows(session), MANDATE, types=TYPES, **kw)) is counts
    assert _signed_at(session) == SIGNED_AT  # ausdruecklich ANY_MANDATE_TYPE: keine Typbindung


def test_mandate_type_needs_its_reader(session):  # noqa: F811
    _doc(session)
    with pytest.raises(ValueError):
        _signed_at(session, mandate_type="anlageberatung", mandate_type_of=None)
    with pytest.raises(ValueError):
        _signed_at(session, mandate_type=proof.ANY_MANDATE_TYPE, mandate_type_of=_type_of)


@pytest.mark.parametrize("reader", ["client_signatures", "client_signed_at", "client_signed_document",
                                    "client_signed_documents"])
def test_mandate_type_binding_has_no_default(session, reader):  # noqa: F811
    """Fail-closed: ohne Typbindung ein TypeError, nie still die ungebundene Regel."""
    import inspect

    params = inspect.signature(getattr(proof, reader)).parameters
    for name in ("mandate_type", "mandate_type_of"):
        assert params[name].kind is inspect.Parameter.KEYWORD_ONLY
        assert params[name].default is inspect.Parameter.empty, (reader, name)
    doc = _doc(session)
    args = {"client_signatures": (_rows(session), MANDATE, TYPES), "client_signed_at": (_rows(session), MANDATE, TYPES),
            "client_signed_document": (_rows(session), MANDATE, doc.id),
            "client_signed_documents": (_rows(session), MANDATE)}[reader]
    extra = {} if reader in ("client_signatures", "client_signed_at") else {"types": TYPES}
    with pytest.raises(TypeError):
        getattr(proof, reader)(*args, **extra)
    with pytest.raises(TypeError):  # ein anderer Wert als str/ANY (z. B. True) ist keine Bindung
        getattr(proof, reader)(*args, **extra, mandate_type=True, mandate_type_of=_type_of)


def test_any_mandate_type_is_no_mandate_type_key():
    from core.customer_terms import contract_mandate_type_key

    assert contract_mandate_type_key(proof.ANY_MANDATE_TYPE) == ""


def test_signed_bytes_chain_and_mandate_type_rules_hold_together(session):  # noqa: F811
    """Beide Blattregeln zusammen (#1197 P3-4 + #1182 P2-3/P3-2): ein Vertrag zaehlt
    nur mit (a) Kundenunterschrift auf genau diesen Bytes, (b) als einziger Kopf
    seiner Kette und (c) fuer den aktuellen Mandatstyp. Jede Regel allein entzieht
    den Nachweis; keine hebt eine andere auf."""
    bound = {"mandate_type": "anlageberatung", "mandate_type_of": _type_of}
    doc = _doc(session, content_json=json.dumps({"mandate_type": "anlageberatung"}))
    assert _signed_at(session, **bound) == SIGNED_AT
    doc.signature_client_document_sha256 = "0" * 64  # (a) andere Bytes unterschrieben
    session.flush()
    assert _signed_at(session, **bound) is None and _signed_at(session) is None
    doc.signature_client_document_sha256 = doc.checksum_sha256
    session.flush()
    twin = _doc(session, raw=b"%PDF-1.4 Zwilling", esigned=False)  # (b) zweiter Kopf
    assert _signed_at(session, **bound) is None
    twin.deleted_at = "2027-01-02T10:00:00.000Z"
    session.flush()
    assert _signed_at(session, **bound) == SIGNED_AT
    assert _signed_at(session, mandate_type="vermoegensverwaltung", mandate_type_of=_type_of) is None  # (c)
    assert _signed_at(session) == SIGNED_AT  # typunabhaengig (begruendet) bleibt (a)+(b)
