"""H285-16 / H285-17 (a-c): Server-Texte, Nachweis-Tag, Mandatsnummer, Ziel-Bezeichnung.

* 16: Server-Antworten an Berater mit echten Umlauten und ohne technische
  Einzelheiten (Leser-Sperre, Anmeldung, Empfehlungs-Warnungen,
  Umsetzungsschritte, fehlende Kapitalmarktannahmen eines Landes).
* 17a: "gueltig ab heute" gilt ab 00:00 Lokalzeit (Europe/Zurich), nicht erst
  ab 00:00 UTC.
* 17b: die Mandatsnummer eines geloeschten Kunden bleibt gesperrt
  (aufbewahrte Unterlagen tragen sie); die Meldung erklaert das.
* 17c: Umbenennen eines Ziels macht die Soll-Allokation nicht veraltet; eine
  fachliche Aenderung (Betrag) weiterhin.

Alle Namen/Werte sind fiktive Testwerte.
"""
from __future__ import annotations

import ast
import re
from datetime import date, datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from core.reason_codes import DomainError
from tests.test_e2e_thierry_goessi_walkthrough import (  # noqa: F401  (Fixtures)
    advisor_user,
    api,
    session_factory,
)
from tests.test_k1_e2e03_fx_freshness import _setup

BACKEND = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# 16: Texte
# ---------------------------------------------------------------------------

ASCII_UMLAUT = re.compile(
    r"\b\w*(moeglich|gueltig|aender|geaendert|pruef|fuer|koenn|ueber|schluessel|loesch|waehl|"
    r"benoetig|noetig|liquiditaet|ungueltig|zurueck)\w*\b", re.I)
CHECKED_FILES = ("routers/auth.py", "services/auth.py", "services/jurisdiction/resolve.py",
                 "routers/mandates.py")
TECHNICAL = re.compile(r"is_current=|deleted_at|CapitalMarketAssumption|BuildingBlock|policy_id|Score >=|Bucket")


def _message_strings(path: str):
    """String-Teile der Meldungen in HTTPException(detail=...)/DomainError(...)
    und der Fehlerklassen der Jurisdiktions-Aufloesung."""
    tree = ast.parse((BACKEND / path).read_text(encoding="utf-8"))
    names = {"HTTPException", "DomainError", "JurisdictionReferenceDataMissingError",
             "JurisdictionNotApprovedError"}
    module_constants = {}
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            module_constants[node.targets[0].id] = node.value
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func.id if isinstance(node.func, ast.Name) else getattr(node.func, "attr", "")
        if func not in names:
            continue
        values = list(node.args) + [kw.value for kw in node.keywords if kw.arg in ("detail", "message")]
        for value in values:
            if isinstance(value, ast.Name) and value.id in module_constants:
                value = module_constants[value.id]
            for sub in ast.walk(value):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    if isinstance(value, ast.Dict) and sub in value.keys:
                        continue
                    yield node.lineno, sub.value


@pytest.mark.parametrize("path", CHECKED_FILES)
def test_server_messages_use_real_umlauts(path):
    bad = [(line, text) for line, text in _message_strings(path)
           if ASCII_UMLAUT.search(text) and not text.isupper()]
    assert not bad, bad


# Codex H-287 (17.12.): routers/privacy.py:782 und routers/system.py:332 trugen noch
# "fuer". Die Wortliste oben kennt nur einzelne Staemme ("verfuegbar", "verknuepft",
# "zustaendig" fehlten). Fuer die beiden Dateien und die bisherigen vier gilt darum
# zusaetzlich die allgemeine Regel: ae/oe/ue nach einem Konsonanten oder am Wortanfang
# ist ein umschriebener Umlaut, ausser das Wort steht in der Ausnahmeliste.
GENERIC_ASCII_UMLAUT = re.compile(r"\b\w*(?:(?<![aeiouqAEIOUQ])(?:ae|oe|ue)|\b[AOU]e)\w*\b")
NOT_AN_UMLAUT = re.compile(
    r"(?i)zuerst|aktuell|manuell|neue|treue|dauer|steuer|genaue|quelle|request|true|value|queue|unique|"
    r"individuell|eventuell|koeffizient|query|issue|virtuell|strukturell|punktuell|visuell|continue|due")
FULL_TEXT_FILES = ("routers/privacy.py", "routers/system.py")
# Nicht an die Oberflaeche: Docstrings, OpenAPI-Beschreibungen, Protokollzeilen, Audit-Werte.
_NOT_SHOWN_KEYWORDS = {"description", "summary", "new_value", "old_value", "field_name", "table_name"}
_LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}


def _ascii_umlaut_words(text: str) -> list[str]:
    return [m.group(0) for m in GENERIC_ASCII_UMLAUT.finditer(text) if not NOT_AN_UMLAUT.search(m.group(0))]


def _shown_strings(path: str):
    """Alle Satz-Literale einer Datei, die an die Oberflaeche gehen koennen."""
    tree = ast.parse((BACKEND / path).read_text(encoding="utf-8"))
    skip: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Module)):
            first = node.body[0] if node.body else None
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                skip.add(id(first.value))
        if isinstance(node, ast.Call):
            hidden = [kw.value for kw in node.keywords if kw.arg in _NOT_SHOWN_KEYWORDS]
            if isinstance(node.func, ast.Attribute) and node.func.attr in _LOG_METHODS:
                hidden += list(node.args)
            for value in hidden:
                skip.update(id(sub) for sub in ast.walk(value))
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            if " " in node.value.strip():
                yield node.lineno, node.value


@pytest.mark.parametrize("path", FULL_TEXT_FILES)
def test_h287_shown_texts_of_privacy_and_system_have_real_umlauts(path):
    bad = [(line, _ascii_umlaut_words(text), text[:80]) for line, text in _shown_strings(path)
           if _ascii_umlaut_words(text)]
    assert not bad, bad


@pytest.mark.parametrize("path", CHECKED_FILES + FULL_TEXT_FILES)
def test_h287_error_messages_pass_the_generic_umlaut_rule(path):
    bad = [(line, _ascii_umlaut_words(text), text[:80]) for line, text in _message_strings(path)
           if _ascii_umlaut_words(text) and not text.isupper()]
    assert not bad, bad


def test_h287_generic_rule_detects_and_spares():
    assert _ascii_umlaut_words("Nur fuer Mitarbeitende") == ["fuer"]
    assert _ascii_umlaut_words("Pruefung und Wartung uebernimmt der Betrieb") == ["Pruefung", "uebernimmt"]
    assert _ascii_umlaut_words("nicht mehr verfuegbar, zustaendig, Aenderung") == ["verfuegbar", "zustaendig", "Aenderung"]
    assert not _ascii_umlaut_words("Bitte zuerst die aktuelle Steuer neu erfassen; manuelle Quelle, neue Dauer")
    assert not _ascii_umlaut_words("Nur für Mitarbeitende")


def test_h287_db_maintenance_answer_separates_diagnosis_from_user_text(caplog):
    import logging
    import types

    from fastapi import HTTPException

    from routers.system import _require_local_sqlite

    db = types.SimpleNamespace(get_bind=lambda: types.SimpleNamespace(dialect=types.SimpleNamespace(name="postgresql")))
    with caplog.at_level(logging.INFO, logger="routers.system"):
        with pytest.raises(HTTPException) as exc:
            _require_local_sqlite(db, "Die Integritätsprüfung")
    detail = exc.value.detail
    assert exc.value.status_code == 409
    assert detail.startswith("Die Integritätsprüfung steht nur bei lokal geführter Datenbank zur Verfügung.")
    assert "Prüfung und Wartung übernimmt der Betrieb der Datenbank." in detail
    assert not re.search(r"SQLite|PostgreSQL|VACUUM|ANALYZE|PRAGMA|postgresql", detail), detail
    assert not _ascii_umlaut_words(detail)
    assert any("postgresql" in rec.getMessage() and "SQLite-Werkzeug" in rec.getMessage() for rec in caplog.records)


def test_h287_staff_only_message_has_umlaut():
    from fastapi import HTTPException

    from routers.privacy import _require_staff

    with pytest.raises(HTTPException) as exc:
        _require_staff(SimpleNamespace(role="client"))
    assert exc.value.status_code == 403 and exc.value.detail == "Nur für Mitarbeitende"
    _require_staff(SimpleNamespace(role="advisor"))


def test_server_messages_have_no_table_or_column_names():
    bad = [(path, line, text) for path in CHECKED_FILES for line, text in _message_strings(path)
           if TECHNICAL.search(text)]
    assert not bad, bad


def test_guard_detects_ascii_umlauts():
    assert ASCII_UMLAUT.search("darf keine Daten aendern")
    assert ASCII_UMLAUT.search("nicht moeglich")
    assert not ASCII_UMLAUT.search("darf keine Daten ändern")


def test_readonly_message_has_umlauts():
    from services.auth import READONLY_ROLE, _enforce_readonly_scope

    user = SimpleNamespace(role=READONLY_ROLE, id="ro-1")
    request = SimpleNamespace(method="POST", url=SimpleNamespace(path="/clients"))
    with pytest.raises(DomainError) as exc:
        _enforce_readonly_scope(user, request)
    assert "ändern" in exc.value.message and "aendern" not in exc.value.message


def test_implementation_steps_show_liquiditaet_with_umlaut():
    from services.portfolio_engine_payload import _implementation_steps

    steps = _implementation_steps(
        [{"asset_class": "Liquiditaet", "delta_weight_bps": -2000, "target_amount_rappen": 10_000_00,
          "current_amount_rappen": 30_000_00, "reserve_rappen": 0}], 100_000_00)
    assert steps == ["Liquidität reduzieren: ca. CHF 20'000"], steps


def test_missing_country_cma_message_is_plain_german(session_factory):
    from services.jurisdiction.exceptions import JurisdictionReferenceDataMissingError
    from services.jurisdiction.resolve import resolve_cma_for_jurisdiction

    with session_factory() as db:
        with pytest.raises(JurisdictionReferenceDataMissingError) as exc:
            resolve_cma_for_jurisdiction(db, "DE")
    text = str(exc.value)
    assert "Kapitalmarktannahmen" in text and "«DE»" in text, text
    assert not TECHNICAL.search(text) and not ASCII_UMLAUT.search(text), text


# ---------------------------------------------------------------------------
# 17a: Kalendertag der Nachweise
# ---------------------------------------------------------------------------

# 15.01.2027 00:30 in Zuerich = 14.01.2027 23:30 UTC.
_INSTANT = datetime(2027, 1, 14, 23, 30, tzinfo=timezone.utc)


class _FrozenDatetime(datetime):
    @classmethod
    def now(cls, tz=None):
        return _INSTANT.astimezone(tz) if tz is not None else _INSTANT.replace(tzinfo=None)


@pytest.mark.parametrize("module", ["services.product_eligibility", "services.cost_disclosure",
                                    "services.recommendation_release_gate"])
def test_evidence_day_is_the_zurich_calendar_day(monkeypatch, module):
    import importlib
    import datetime as _dt

    mod = importlib.import_module(module)
    if module == "services.cost_disclosure":
        monkeypatch.setattr(mod, "datetime", SimpleNamespace(datetime=_FrozenDatetime, timezone=_dt.timezone))
        today = mod._evidence_today()
    else:
        monkeypatch.setattr(mod, "datetime", _FrozenDatetime)
        today = mod.evidence_today() if module.endswith("eligibility") else mod._today_utc()
    assert today == "2027-01-15", today


def test_evidence_valid_from_today_is_valid_just_after_local_midnight(monkeypatch):
    import services.product_eligibility_governance as gov

    monkeypatch.setattr(gov, "datetime", _FrozenDatetime)
    attribute = SimpleNamespace(status="approved", as_of="2027-01-15", valid_until="2027-12-31")
    assert gov.evidence_status(attribute) == "valid"


# ---------------------------------------------------------------------------
# 17b: Mandatsnummer eines geloeschten Kunden
# ---------------------------------------------------------------------------

def _client(api, advisor_user, number):
    resp = api.post("/clients", json={
        "client_number": number, "first_name": "Test", "last_name": "Kunde " + number,
        "advisor_id": advisor_user.id, "household_type": "Einzelperson",
        "birth_date": "1970-01-01", "tax_domicile": "CH", "data_classification": "synthetic",
    })
    assert resp.status_code == 201, resp.text[:300]
    return resp.json()["id"]


def _mandate(api, client_id, number):
    return api.post(f"/clients/{client_id}/mandates", json={
        "mandate_number": number, "mandate_type": "Vermögensverwaltung", "base_currency": "CHF",
    })


def test_mandate_number_of_deleted_client_stays_blocked_with_explanation(api, advisor_user):
    first = _client(api, advisor_user, "H285-K1")
    assert _mandate(api, first, "H285-M-1").status_code == 201
    assert api.delete(f"/clients/{first}").status_code == 204
    second = _client(api, advisor_user, "H285-K2")
    again = _mandate(api, second, "H285-M-1")
    assert again.status_code == 409, again.text[:300]
    detail = again.json()["detail"]
    assert "bereits vergeben" in detail and "nach dem Löschen" in detail, detail
    assert _mandate(api, second, "H285-M-2").status_code == 201


# ---------------------------------------------------------------------------
# 17c: Ziel umbenennen
# ---------------------------------------------------------------------------

def _first_goal(api, mandate_id):
    goals = api.get(f"/mandates/{mandate_id}/goals")
    assert goals.status_code == 200, goals.text[:300]
    return goals.json()[0]


def test_renaming_a_goal_keeps_the_strategy_fresh(api, advisor_user):
    mandate_id = _setup(api, advisor_user, usd=False)
    goal = _first_goal(api, mandate_id)
    renamed = api.put(f"/mandates/{mandate_id}/goals/{goal['id']}", json={"label": goal["label"] + " (neu)"})
    assert renamed.status_code == 200, renamed.text[:300]
    payload = api.get(f"/mandates/{mandate_id}/target-allocation/current/payload")
    assert payload.status_code == 200, payload.text[:400]


def test_changing_a_goal_amount_still_makes_the_strategy_stale(api, advisor_user):
    mandate_id = _setup(api, advisor_user, usd=False)
    goal = _first_goal(api, mandate_id)
    field = "target_amount_rappen" if goal.get("target_amount_rappen") else "target_wealth_rappen"
    changed = api.put(f"/mandates/{mandate_id}/goals/{goal['id']}", json={field: int(goal[field]) + 10_000_00})
    assert changed.status_code == 200, changed.text[:300]
    stale = api.get(f"/mandates/{mandate_id}/target-allocation/current/payload")
    assert stale.status_code == 409, stale.text[:400]
