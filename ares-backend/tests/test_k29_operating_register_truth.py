"""K-29 (Kaeuferpruefung H-282): das Betriebswerte-Register verspricht nur
Sperren, die es im Code gibt.

Vorher behauptete der Kopf des Registers pauschal, jeder fehlende Wert sperre
"die abhaengige Funktion mit dem angegebenen Reason-Code". Fuer 21 von 47
Werten kam der Code nirgends im Produkt vor. Jetzt traegt jeder Eintrag
``enforcement`` (startup, runtime, release_tool, organizational) und
``enforced_in``; dieser Test prueft beide Richtungen gegen den Quelltext:

* behauptete Sperre -> der Code steht in jeder genannten Datei in
  ausfuehrbarem Code (nicht nur in Kommentar oder Docstring);
* ``organizational`` -> der Code kommt im Produktcode nirgends vor (wer spaeter
  eine Sperre baut, muss das Register nachfuehren);
* ``startup`` in ``config.py`` -> der Code wird von einer ``*_problem``-Funktion
  geliefert, die ein Settings-Validator aufruft (Start scheitert wirklich).
"""
from __future__ import annotations

import ast
import json
import re
from collections import Counter
from pathlib import Path

import pytest

BACKEND = Path(__file__).resolve().parents[1]
REPO = BACKEND.parent
REGISTER = BACKEND / "config" / "bank_operating_values.json"
HANDBOOK = REPO / "docs" / "handbuch" / "installation.md"
KINDS = ("startup", "runtime", "release_tool", "organizational")
LOCKING = ("startup", "runtime", "release_tool")


def _register() -> dict:
    return json.loads(REGISTER.read_text(encoding="utf-8"))


def _values() -> list[dict]:
    return _register()["values"]


def _docstrings(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if body and isinstance(body[0], ast.Expr) and isinstance(body[0].value, ast.Constant) \
                    and isinstance(body[0].value.value, str):
                found.add(id(body[0].value))
    return found


def executable_occurrences(path: Path, code: str) -> list[ast.AST]:
    """Vorkommen von ``code`` als Name, Attribut oder Zeichenkette im
    ausfuehrbaren Code von ``path`` -- Kommentare und Docstrings zaehlen nicht."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    skip = _docstrings(tree)
    word = re.compile(rf"(?<![A-Z0-9_]){re.escape(code)}(?![A-Z0-9_])")
    hits: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            if word.search(node.value):
                hits.append(node)
        elif isinstance(node, ast.Attribute) and node.attr == code:
            hits.append(node)
        elif isinstance(node, ast.Name) and node.id == code:
            hits.append(node)
    return hits


def _product_sources() -> list[Path]:
    files = [p for p in BACKEND.rglob("*.py")
             if "tests" not in p.relative_to(BACKEND).parts and "build" not in p.relative_to(BACKEND).parts]
    files += sorted((REPO / "scripts").glob("*.py"))
    return files


def _problem_functions_called_by_validators() -> dict[str, ast.FunctionDef]:
    """``*_problem``-Funktionen aus config.py, die (direkt oder ueber eine
    andere ``*_problem``-Funktion) von einem Settings-Validator aufgerufen werden."""
    tree = ast.parse((BACKEND / "config.py").read_text(encoding="utf-8"))
    functions = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}

    def calls(node: ast.AST) -> set[str]:
        return {c.func.id for c in ast.walk(node) if isinstance(c, ast.Call) and isinstance(c.func, ast.Name)}

    settings_cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "Settings")
    reached: set[str] = set()
    todo = [name for method in settings_cls.body if isinstance(method, ast.FunctionDef)
            for name in calls(method) if name in functions]
    while todo:
        name = todo.pop()
        if name in reached:
            continue
        reached.add(name)
        todo += [n for n in calls(functions[name]) if n in functions]
    return {name: functions[name] for name in reached}


def test_register_has_47_values_and_every_entry_states_its_enforcement():
    register = _register()
    values = register["values"]
    assert len(values) == 47
    assert register["enforcement_values"] == list(KINDS)
    for row in values:
        assert row.get("enforcement") in KINDS, row["id"]
        assert len(row.get("enforcement_note") or "") >= 20, row["id"]
        if row["enforcement"] in LOCKING:
            assert row["enforced_in"], f"{row['id']}: Sperre ohne Fundstelle"
        else:
            assert row["enforced_in"] == [], f"{row['id']}: organisatorisch, aber Fundstelle genannt"
            assert "Keine Software-Sperre" in row["enforcement_note"], row["id"]


def test_notice_no_longer_promises_a_lock_for_every_value():
    notice = _register()["notice"]
    assert "sperrt die abhaengige Funktion mit dem angegebenen Reason-Code" not in notice
    assert "organizational" in notice and "keine Software-Sperre" in notice


@pytest.mark.parametrize("row", [r for r in _values() if r.get("enforcement") in LOCKING] or [None],
                         ids=lambda r: r["id"] if r else "keine")
def test_claimed_lock_exists_in_code(row):
    assert row is not None, "Register nennt keine einzige Sperre"
    code = row["block_reason"]
    for rel in row["enforced_in"]:
        path = REPO / rel
        assert path.is_file(), f"{row['id']}: {rel} fehlt"
        assert "tests" not in Path(rel).parts, f"{row['id']}: Fundstelle ist ein Test"
        assert executable_occurrences(path, code), (
            f"{row['id']}: {code} steht in {rel} nicht in ausfuehrbarem Code")
    if row["enforcement"] == "release_tool":
        assert all(rel.startswith("scripts/") for rel in row["enforced_in"]), row["id"]


def test_startup_locks_are_reached_by_a_settings_validator_or_the_worker_start():
    reached = _problem_functions_called_by_validators()
    assert "_server_profile_problem" in reached and "_oidc_problem" in reached
    in_validators: set[str] = set()
    for function in reached.values():
        for node in ast.walk(function):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = re.match(r"([A-Z][A-Z0-9_]+): ", node.value)
                if match:
                    in_validators.add(match.group(1))
    for row in _values():
        if row.get("enforcement") != "startup":
            continue
        if "ares-backend/config.py" in row["enforced_in"]:
            assert row["block_reason"] in in_validators, (
                f"{row['id']}: {row['block_reason']} wird von keinem Settings-Validator geliefert")
        else:
            # worker.lease_policy: der Worker-Start selbst bricht ab.
            assert row["enforced_in"] == ["ares-backend/services/server_profile.py"], row["id"]
            source = (BACKEND / "services" / "server_profile.py").read_text(encoding="utf-8")
            assert re.search(rf"raise ServerProfileError\(\s*{row['block_reason']}\b", source), row["id"]


def test_organizational_values_have_no_hidden_lock_in_product_code():
    organizational = {r["block_reason"]: r["id"] for r in _values() if r.get("enforcement") == "organizational"}
    assert organizational, "kein organisatorischer Eintrag -- Register neu pruefen"
    for path in _product_sources():
        text = path.read_text(encoding="utf-8", errors="replace")
        for code, value_id in organizational.items():
            assert code not in text, (
                f"{value_id}: {code} kommt in {path.relative_to(REPO)} vor -- enforcement im Register nachfuehren")


def test_every_register_code_delivered_by_a_validator_is_marked_as_lock():
    """Gegenrichtung: liefert ein Settings-Validator einen Register-Code, darf
    der Eintrag nicht als organisatorisch gefuehrt sein."""
    by_code = {r["block_reason"]: r for r in _values()}
    for function in _problem_functions_called_by_validators().values():
        for node in ast.walk(function):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                match = re.match(r"([A-Z][A-Z0-9_]+): ", node.value)
                if match and match.group(1) in by_code:
                    assert by_code[match.group(1)]["enforcement"] == "startup", match.group(1)


def test_session_policy_lock_is_real():
    """idp.session_policy war ein Versprechen ohne Sperre; jetzt verweigert der
    Start mit Unternehmens-Login ohne ausdruecklich gesetzten Leerlauf."""
    from types import SimpleNamespace

    from config import _oidc_problem

    jwks = json.dumps({"keys": [{"kty": "EC", "crv": "P-256", "kid": "k1", "use": "sig", "alg": "ES256",
                                 "x": "f83OJ3D2xF1Bg8vub9tLe1gHMzV76e8Tus9uPHvRVEU",
                                 "y": "x_FEzRu9m36HLN_tue659LNpXW6pCyStikYjKIWI5a0"}]})
    base = dict(oidc_enabled=True, server_profile=True, oidc_issuer="https://idp.example",
                oidc_client_id="ares", oidc_authorization_endpoint="https://idp.example/auth",
                oidc_token_endpoint="https://idp.example/token", oidc_jwks=jwks, oidc_client_private_key="pem",
                oidc_client_key_id="k", oidc_clock_skew_seconds=30, oidc_tenant_id="t-a", oidc_group_claim="groups",
                oidc_group_role_map=json.dumps({"g-1": "advisor"}), oidc_accepted_acr="mfa",
                oidc_local_login="disabled", oidc_post_login_path="/", public_base_url="https://ares.example",
                session_idle_minutes=30)
    explicit = SimpleNamespace(**base, model_fields_set={"oidc_enabled", "session_idle_minutes"})
    default_only = SimpleNamespace(**base, model_fields_set={"oidc_enabled"})
    assert _oidc_problem(explicit) is None
    assert str(_oidc_problem(default_only)).startswith("SESSION_POLICY_MISSING")
    assert str(_oidc_problem(SimpleNamespace(**{**base, "session_idle_minutes": 0},
                                             model_fields_set={"session_idle_minutes"}))
               ).startswith("SESSION_POLICY_MISSING")


def test_installation_manual_lists_every_value_with_the_same_enforcement():
    """Das Installationshandbuch wiederholt die Sperrart je Betriebswert; die
    Tabelle darf vom Register nicht abweichen."""
    labels = {"startup": "Start verweigert", "runtime": "Funktion lehnt ab",
              "release_tool": "Release-Werkzeug bricht ab", "organizational": "keine Software-Sperre"}
    text = HANDBOOK.read_text(encoding="utf-8")
    rows = dict(re.findall(r"^\| `([a-z_.]+)` \| ([^|]+?) \|", text, flags=re.MULTILINE))
    values = _values()
    assert set(rows) == {r["id"] for r in values}
    for row in values:
        assert rows[row["id"]] == labels[row["enforcement"]], row["id"]
    counts = Counter(r["enforcement"] for r in values)
    assert f"{counts['organizational']} von {len(values)}" in text
