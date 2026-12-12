"""H-226 B1c (§7.3): Migrationen folgen Expand/Contract.

Waehrend eines Rollouts laeuft die alte App-Version gegen das neue Schema
(``SCHEMA_COMPATIBLE_REVISIONS``). Das geht nur, wenn eine Revision das Schema
erweitert und nichts entfernt, umbenennt oder verschaerft, worauf die alte
Version angewiesen ist. Destruktive Schritte sind deshalb nur in einer
ausdruecklich markierten Contract-Revision erlaubt::

    ares_migration_phase = "contract"
    ares_contract_reason = "<welche Vorversion den Zustand nicht mehr braucht>"

Bestehende Revisionen mit solchen Schritten (vor B1c) sind namentlich
eingefroren; die Liste darf nur schrumpfen.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

VERSIONS = Path(__file__).resolve().parents[1] / "alembic" / "versions"

DESTRUCTIVE_CALLS = frozenset({"drop_table", "drop_column", "rename_table"})
DESTRUCTIVE_SQL = re.compile(
    r"\b(DROP\s+TABLE|DROP\s+COLUMN|RENAME\s+TO|RENAME\s+COLUMN|SET\s+NOT\s+NULL|ALTER\s+COLUMN\s+\S+\s+TYPE)\b",
    re.IGNORECASE,
)

# Eingefrorener Altbestand (Stand B1c). Nur entfernen, nie ergaenzen.
LEGACY_DESTRUCTIVE = frozenset({
    "74e3e973ea09_ccx_p5b_channel_sequence_ic_release.py",
    "94089093281c_wealth_tenant_database_boundary.py",
    "b5e2c9d4a7f1_seed_columns_bigint.py",
    "f6b1d4a8c2e7_money_columns_bigint.py",
})


def _literal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        return "".join(v.value if isinstance(v, ast.Constant) else "X" for v in node.values)
    return None


def destructive_steps(source: str) -> list[str]:
    tree = ast.parse(source)
    upgrade = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "upgrade"), None)
    if upgrade is None:
        return []
    hits: set[str] = set()
    for node in ast.walk(upgrade):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if name in DESTRUCTIVE_CALLS:
                hits.add(name)
            if name == "alter_column":
                for kw in node.keywords:
                    if kw.arg == "nullable" and isinstance(kw.value, ast.Constant) and kw.value.value is False:
                        hits.add("alter_column(nullable=False)")
                    if kw.arg in {"new_column_name", "type_"}:
                        hits.add(f"alter_column({kw.arg})")
        text = _literal(node)
        if text and (match := DESTRUCTIVE_SQL.search(text)):
            hits.add("sql:" + re.sub(r"\s+", " ", match.group(0)).upper())
    return sorted(hits)


def _declares_contract(source: str) -> bool:
    tree = ast.parse(source)
    values = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            values[node.targets[0].id] = _literal(node.value)
    return values.get("ares_migration_phase") == "contract" and len(values.get("ares_contract_reason") or "") >= 20


def _revisions() -> list[Path]:
    return sorted(p for p in VERSIONS.glob("*.py") if p.name != "__init__.py")


def test_new_revisions_are_expand_only_unless_marked_contract():
    offenders = {}
    for path in _revisions():
        if path.name in LEGACY_DESTRUCTIVE:
            continue
        source = path.read_text(encoding="utf-8")
        steps = destructive_steps(source)
        if steps and not _declares_contract(source):
            offenders[path.name] = steps
    assert not offenders, offenders


def test_legacy_list_only_shrinks():
    """Jeder eingefrorene Eintrag existiert noch und ist wirklich destruktiv."""
    for name in LEGACY_DESTRUCTIVE:
        path = VERSIONS / name
        assert path.is_file(), name
        assert destructive_steps(path.read_text(encoding="utf-8")), f"{name}: aus der Liste entfernen"


@pytest.mark.parametrize(("snippet", "expected"), [
    ("op.drop_column('t', 'c')", "drop_column"),
    ("op.drop_table('t')", "drop_table"),
    ("op.alter_column('t', 'c', nullable=False)", "alter_column(nullable=False)"),
    ("op.alter_column('t', 'c', new_column_name='d')", "alter_column(new_column_name)"),
    ("op.execute('ALTER TABLE t RENAME COLUMN a TO b')", "sql:RENAME COLUMN"),
    ("op.execute(f'ALTER TABLE \"{t}\" ALTER COLUMN \"{c}\" TYPE BIGINT')", "sql:ALTER COLUMN \"X\" TYPE"),
    ("op.execute('ALTER TABLE t ALTER COLUMN c SET NOT NULL')", "sql:SET NOT NULL"),
])
def test_detector_sees_destructive_steps(snippet, expected):
    source = f"def upgrade():\n    {snippet}\n\ndef downgrade():\n    op.drop_table('t')\n"
    assert expected in destructive_steps(source)


@pytest.mark.parametrize("snippet", [
    "op.add_column('t', sa.Column('c', sa.String(), nullable=True))",
    "op.create_table('t', sa.Column('id', sa.String(), primary_key=True))",
    "op.create_index('ix', 't', ['c'])",
    "op.execute('DROP TRIGGER IF EXISTS trg ON t')",
])
def test_detector_accepts_expand_steps(snippet):
    assert destructive_steps(f"def upgrade():\n    {snippet}\n") == []


def test_contract_marker_requires_reason():
    base = "def upgrade():\n    op.drop_column('t', 'c')\n"
    assert not _declares_contract(base)
    assert not _declares_contract('ares_migration_phase = "contract"\n' + base)
    assert _declares_contract(
        'ares_migration_phase = "contract"\nares_contract_reason = "Version 1.4 liest die Spalte nicht mehr."\n' + base
    )
