"""H-282 §8 P2: CSV-Import nahm nur UTF-8 an.

Excel unter Windows (CH) speichert «CSV (Trennzeichen-getrennt)» als
Windows-1252; ein Fondsuniversum mit «Aktien Schweiz», «Zürich» oder «Fonds
Société» wurde mit 422 abgelehnt. Erwartung: dieselben Zeilen kommen aus
UTF-8, UTF-8 mit BOM, UTF-16 (Excel «Unicode-Text») und Windows-1252 identisch.
"""
from __future__ import annotations

import ast
import csv
import io
from pathlib import Path

import pytest
from fastapi import HTTPException

from routers.review import _decode_csv_upload

TEXT = "name;isin;domicile\r\nAktien Schweiz Zürich;CH0012345678;CH\r\nFonds Société Générale – Euro;LU0123456789;LU\r\n"


def _rows(text: str) -> list[dict]:
    return list(csv.DictReader(io.StringIO(text), delimiter=";"))


@pytest.mark.parametrize("encoded", [
    TEXT.encode("utf-8"),
    TEXT.encode("utf-8-sig"),
    TEXT.encode("utf-16"),
    TEXT.encode("cp1252"),
], ids=["utf8", "utf8-bom", "utf16-bom", "excel-cp1252"])
def test_excel_encodings_give_the_same_rows(encoded):
    assert _rows(_decode_csv_upload(encoded)) == _rows(TEXT)


def test_garbage_bytes_are_rejected_not_imported_as_mojibake():
    with pytest.raises(HTTPException) as exc:
        _decode_csv_upload(b"name;isin\r\n\x00\x01\x02\x81\x8d;x\r\n")
    assert exc.value.status_code == 422


def test_both_csv_import_endpoints_use_the_decoder():
    src = Path(__file__).resolve().parents[1] / "routers" / "review.py"
    tree = ast.parse(src.read_text(encoding="utf-8"))
    users = {
        node.name for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        and any(isinstance(c, ast.Call) and getattr(c.func, "id", None) == "_decode_csv_upload" for c in ast.walk(node))
    }
    assert {"import_products_csv", "import_sustainability_attributes_csv"} <= users, users
    assert 'decode("utf-8-sig")' not in src.read_text(encoding="utf-8").split("def _decode_csv_upload")[0]
