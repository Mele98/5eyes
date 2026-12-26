"""Text aller Flowables eines PDF-Aufbaus, auch in Bloecken und Tabellen.

H-314 W4-2: der Kostenvergleich ist eine echte Tabelle (vorher Absatzzeilen
mit «·»), Titel und Tabelle stehen als Einheit in ``KeepTogether``. Tests,
die den Text der obersten Ebene sammelten, lesen ueber diese Hilfe auch
Zellen und Bloecke -- dieselben Aussagen, nicht weniger.
"""
from __future__ import annotations


def flowable_texts(flowables) -> list[str]:
    out: list[str] = []
    for f in flowables or ():
        txt = getattr(f, "text", None)
        if txt:
            out.append(str(txt))
        content = getattr(f, "_content", None)
        if content:
            out.extend(flowable_texts(content))
        cells = getattr(f, "_cellvalues", None)
        if cells:
            for row in cells:
                for cell in row:
                    if isinstance(cell, (list, tuple)):
                        out.extend(flowable_texts(cell))
                    elif getattr(cell, "text", None):
                        out.append(str(cell.text))
                    elif isinstance(cell, str) and cell:
                        out.append(cell)
    return out
