"""Sprint U-10 (2026-05-30, Roadmap-Punkt 10): DSG-konformer Kunden-
Datenexport.

Gesetzliche Grundlage
---------------------
Schweizer Datenschutzgesetz (DSG, in Kraft seit 2023) Art. 25:
Recht auf Auskunft. Die betroffene Person kann von jeder Person, die
Daten ueber sie bearbeitet, Auskunft verlangen ueber ALLE Personen-
daten, die ueber sie bearbeitet werden. Format muss "in einem ueb-
lichen elektronischen Format" sein.

Was dieser Service liefert
--------------------------
Eine stabile JSON-Struktur mit allen Daten, die das Ares-System zu
einem Kunden gespeichert hat. Aufgeteilt in thematische Sektionen,
sodass der Berater dem Kunden den Export verstaendlich erklaeren kann.

Was bewusst NICHT geliefert wird
--------------------------------
- Berater-Stammdaten (anderes Datensubjekt)
- Produkt-Stammdaten / Marktdaten (kein Personenbezug)
- Capital-Market-Assumptions / House-Matrix (kein Personenbezug)
- Andere Mandate / andere Kunden (Mandantentrennung)

Aufbewahrungsfristen
--------------------
Werden im Export als Metadaten pro Tabelle dokumentiert (siehe
RETENTION_NOTES unten). Konkrete Loeschung folgt in einem eigenen
Sprint (Loeschanspruch, Art. 32 DSG).
"""
from __future__ import annotations

import functools
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.orm import Session

from core.export_row_notes import row_note
from models.clients import Client, ClientNationality, ClientOptHistory


SCHEMA_VERSION = 1

# DSG-konforme Aufbewahrungs-Hinweise pro Tabelle. Wird im Export
# mit-geliefert, damit der Kunde versteht, warum welcher Datensatz
# wie lange aufbewahrt wird.
#
# H7 C-6 (Compliance-Audit 2026-11-07, Luecke 6): die frueheren Texte
# zitierten "OR Art. 962" (betrifft anerkannte Rechnungslegungsstandards,
# nicht die Aufbewahrung) und FIDLEG-Artikel als Aufbewahrungsnorm (Art. 6,
# 9, 11, 19, 21). FIDLEG regelt die Dokumentation (Art. 15), aber keine
# eigene Frist; die 10 Jahre folgen aus GwG Art. 7 Abs. 3 (Sorgfaltspflicht-
# Belege), OR 958f (Buecher und Buchungsbelege) und der Beweissicherung waehrend
# der Verjaehrungsfrist (OR 127). Fristbeginn ist das Ende der Kunden-
# beziehung bzw. des Mandats, nicht der Eintrag. Die Hinweise gehen an
# Kundinnen und Kunden (DSG Art. 19/25): nur gesicherte Zitate.
_RELATIONSHIP_EVIDENCE = (
    "Während der Kundenbeziehung und 10 Jahre nach deren Ende "
    "(Beweissicherung während der Verjährungsfrist, OR Art. 127)."
)
_FIDLEG_DOCUMENTATION = (
    "Während des Mandats und 10 Jahre nach dessen Ende (Dokumentationspflicht "
    "Art. 15 FIDLEG; Frist zur Beweissicherung, OR Art. 127)."
)
RETENTION_NOTES: dict[str, str] = {
    "clients": (
        "Während der Kundenbeziehung und mindestens 10 Jahre nach deren Ende "
        "(GwG Art. 7 Abs. 3; Beweissicherung, OR Art. 127)."
    ),
    "mandates": (
        "Während des Mandats und 10 Jahre nach dessen Ende (Beweissicherung, "
        "OR Art. 127; Buchungsbelege OR Art. 958f)."
    ),
    "risk_assessments": _FIDLEG_DOCUMENTATION,
    "risk_assessment_answers": _FIDLEG_DOCUMENTATION,
    "suitability_checks": _FIDLEG_DOCUMENTATION,
    "client_knowledge": _FIDLEG_DOCUMENTATION,
    "advisory_log": _FIDLEG_DOCUMENTATION,
    "recommendation_runs": _FIDLEG_DOCUMENTATION,
    "recommendation_positions": _FIDLEG_DOCUMENTATION,
    "recommendation_holdings": _FIDLEG_DOCUMENTATION,
    "target_allocations": _FIDLEG_DOCUMENTATION,
    "strategy_snapshots": _FIDLEG_DOCUMENTATION,
    "wealth_positions": _RELATIONSHIP_EVIDENCE,
    "cashflows": _RELATIONSHIP_EVIDENCE,
    "wealth_inflows": _RELATIONSHIP_EVIDENCE,
    "goals": _RELATIONSHIP_EVIDENCE,
    "planning_assumptions": _RELATIONSHIP_EVIDENCE,
    "contract_documents": (
        "Während des Vertrags und 10 Jahre nach dessen Ende (Beweissicherung, "
        "OR Art. 127; soweit Buchungsbeleg OR Art. 958f)."
    ),
    "conflict_of_interest_disclosure": _FIDLEG_DOCUMENTATION,
    "mandate_report_notes": _FIDLEG_DOCUMENTATION,
    # L2c (H-192): versionierte Berichtsnotizen und Gruende der Empfehlung.
    "mandate_report_note_versions": _FIDLEG_DOCUMENTATION,
    "advice_rationales": _FIDLEG_DOCUMENTATION,
    # L2c: append-only Nachweise mit versiegelten Freitexten (Auskunft
    # vollstaendig, CTO-Entscheid "alle Personendaten").
    "risk_override_decisions": _FIDLEG_DOCUMENTATION,
    "risk_profile_signoffs": _FIDLEG_DOCUMENTATION,
    "financial_coverage_attestations": _FIDLEG_DOCUMENTATION,
    "investment_preference_decisions": _FIDLEG_DOCUMENTATION,
    "goal_revision_decisions": _RELATIONSHIP_EVIDENCE,
    "review_trigger": _FIDLEG_DOCUMENTATION,
    "protocol_baustein_selections": _FIDLEG_DOCUMENTATION,
    "client_nationalities": (
        "Während der Kundenbeziehung und mindestens 10 Jahre nach deren Ende "
        "(GwG Art. 7 Abs. 3)."
    ),
    "client_opt_history": _FIDLEG_DOCUMENTATION,
    "audit_log": (
        "Mindestens 10 Jahre; kundenbezogene Einträge bis 10 Jahre nach Ende "
        "der Kundenbeziehung (Beweissicherung, OR Art. 127)."
    ),
}


# H-389 (A1210b-06): Vermerk je exportierter Zeile, deren gespeicherte Werte
# ein Fachdienst beim Lesen sperrt (Regel angemeldet in core.export_row_notes).
# Das Auskunftsrecht verlangt die gespeicherten Daten: der Rohwert bleibt
# vollstaendig, der Vermerk nennt, was heute zurueckgehalten wird und warum.
def _with_row_notes(db: Session, table: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    note = row_note(table)
    if note is None:
        return rows
    for row in rows:
        extra = note(db, row)
        if extra:
            row.update(extra)
    return rows


def export_client_data(db: Session, client_id: str) -> dict[str, Any]:
    """Liefert den vollstaendigen DSG-Export fuer einen Kunden.

    Parameter
    ---------
    db
        Aktive SQLAlchemy-Session.
    client_id
        Client.id des zu exportierenden Kunden.

    Returns
    -------
    Stabiles JSON-Schema:
    {
      "schema_version": 1,
      "exported_at": "2026-05-30T...Z",
      "client_id": "...",
      "client_number": "C-...",
      "legal_basis": {...},                    # DSG-Hinweise
      "retention_notes": {...},                # pro Tabelle
      "manifest": {                            # Zeilen-Counts pro Sektion
        "clients": 1, "mandates": 2, ...
      },
      "complete": true,                        # False sobald IRGENDEINE
                                                # Sektion fehlgeschlagen ist
                                                # (PRIV-002, siehe unten)
      "section_status": {                      # "ok" | "error" pro Sektion,
        "risk_assessments": "ok", ...          # die frueher einen Fehler
      },                                        # lautlos verschluckt haette
      "section_errors": {                      # nur befuellt fuer Sektionen
        # "wealth_positions": "Sektion konnte nicht geladen werden ..."
      },
      "sections": {
        "client":              {...},          # Stammdaten
        "client_nationalities": [...],
        "client_opt_history":   [...],
        "client_knowledge":     [...],
        "mandates":             [...],
        "risk_assessments":     [...],
        "risk_assessment_answers": [...],
        "suitability_checks":   [...],
        "target_allocations":   [...],
        "recommendation_runs":  [...],
        "recommendation_positions": [...],
        "advisory_log":         [...],
        "wealth_positions":     [...],
        "cashflows":            [...],
        "wealth_inflows":       [...],
        "goals":                [...],
        "planning_assumptions": [...],
        "contract_documents":   [...],
        "conflict_of_interest_disclosure": [...],
        "mandate_report_notes": [...],
        "review_trigger":       [...],
        "strategy_snapshots":   [...],
        "protocol_baustein_selections": [...],
        "audit_log":            [...]          # nur Eintraege zu diesem Kunden
      }
    }

    Wirft `ValueError` wenn der Kunde nicht existiert.

    Fehlersichtbarkeit (PRIV-002, Codex-Audit 2026-08/09)
    ------------------------------------------------------
    Fast alle Sektionen (ausser "client", "client_nationalities",
    "client_opt_history" und "mandates", die schon vorher ungefangene
    Fehler nach oben durchgereicht haben) wurden frueher von einem
    breiten `except Exception: return []` in der jeweiligen
    `_query_*`-Funktion abgefangen. Ein DB-/Schema-Fehler in EINER
    Sektion fuehrte damit lautlos zu einer leeren Liste -- der
    Gesamt-Export sah trotzdem vollstaendig erfolgreich aus, obwohl er
    unvollstaendig war. Fuer einen DSG-Art.-25-Auskunftsexport ist das
    inakzeptabel.

    Die Resilienz bleibt erhalten (ein Sektionsfehler crasht weiterhin
    NICHT den gesamten Export), aber jetzt sichtbar ueber die drei
    zusaetzlichen Top-Level-Felder `complete`, `section_status` und
    `section_errors` (siehe Schema oben). Die Rohdaten in `sections`
    und die Zeilen-Counts in `manifest` bleiben bei einem erfolgreichen
    Export unveraendert -- rein additiv.
    """
    client = db.query(Client).filter(Client.id == client_id).first()
    if client is None:
        raise ValueError(f"Client {client_id!r} nicht gefunden.")

    mandate_ids = _collect_mandate_ids(db, client_id)
    section_status: dict[str, str] = {}
    section_errors: dict[str, str] = {}

    def _s(name: str, builder) -> Any:
        return _run_section(section_status, section_errors, name, builder)

    sections: dict[str, Any] = {
        "client": _serialize_one(client),
        "client_nationalities": _serialize_list(
            db.query(ClientNationality)
            .filter(ClientNationality.client_id == client_id)
            .all()
        ),
        "client_opt_history": _serialize_list(
            db.query(ClientOptHistory)
            .filter(ClientOptHistory.client_id == client_id)
            .all()
        ),
        "client_knowledge": _s("client_knowledge", lambda: _query_client_knowledge(db, client_id)),
        "mandates": _query_mandates(db, client_id),
        "risk_assessments": _s("risk_assessments", lambda: _query_risk_assessments(db, mandate_ids)),
        "risk_assessment_answers": _s(
            "risk_assessment_answers", lambda: _query_risk_assessment_answers(db, mandate_ids)
        ),
        "suitability_checks": _s("suitability_checks", lambda: _query_suitability_checks(db, mandate_ids)),
        "target_allocations": _s("target_allocations", lambda: _query_target_allocations(db, mandate_ids)),
        "recommendation_runs": _s("recommendation_runs", lambda: _query_recommendation_runs(db, mandate_ids)),
        "recommendation_positions": _s(
            "recommendation_positions", lambda: _query_recommendation_positions(db, mandate_ids)
        ),
        "recommendation_holdings": _s(
            "recommendation_holdings", lambda: _query_recommendation_holdings(db, mandate_ids)
        ),
        "advisory_log": _s("advisory_log", lambda: _query_advisory_log(db, mandate_ids)),
        "wealth_positions": _s("wealth_positions", lambda: _query_wealth_positions(db, client_id)),
        "cashflows": _s("cashflows", lambda: _query_cashflows(db, client_id)),
        "wealth_inflows": _s("wealth_inflows", lambda: _query_wealth_inflows(db, client_id)),
        "goals": _s("goals", lambda: _query_goals(db, mandate_ids)),
        "planning_assumptions": _s(
            "planning_assumptions", lambda: _query_planning_assumptions(db, mandate_ids)
        ),
        "contract_documents": _s(
            "contract_documents", lambda: _query_contract_documents(db, mandate_ids)
        ),
        "conflict_of_interest_disclosure": _s(
            "conflict_of_interest_disclosure", lambda: _query_conflict_disclosures(db, mandate_ids)
        ),
        "mandate_report_notes": _s(
            "mandate_report_notes", lambda: _query_mandate_report_notes(db, mandate_ids)
        ),
        "mandate_report_note_versions": _s(
            "mandate_report_note_versions",
            lambda: _query_rows_by_mandate(db, "mandate_report_note_versions", mandate_ids, "version"),
        ),
        "advice_rationales": _s(
            "advice_rationales",
            lambda: _query_rows_by_mandate(db, "advice_rationales", mandate_ids, "recorded_at"),
        ),
        **{
            table: _s(table, lambda table=table: _query_rows_by_mandate(db, table, mandate_ids, "id"))
            for table in _SEALED_EVIDENCE_SECTIONS
        },
        "review_trigger": _s("review_trigger", lambda: _query_review_trigger(db, mandate_ids)),
        "strategy_snapshots": _s(
            "strategy_snapshots", lambda: _query_strategy_snapshots(db, mandate_ids)
        ),
        "protocol_baustein_selections": _s(
            "protocol_baustein_selections",
            lambda: _query_protocol_baustein_selections(db, mandate_ids),
        ),
        "audit_log": _s("audit_log", lambda: _query_audit_log(db, client_id, mandate_ids)),
    }

    # Vollaudit H-224 (DSG Art. 25): jede weitere Tabelle des Loeschinventars
    # mit Bezug zu diesem Kunden -- vorher fehlten 36 Tabellen (u.a. Sorgfalts-
    # pflicht, KYC-Bestaetigungen, Steuerdomizile, Portalkonto) still, obwohl
    # der Export ``complete: true`` meldete. Gleiche Zeilenauswahl wie das
    # Loeschgesuch (privacy_erasure._ClientScope); Geheimnisse bleiben draussen.
    for table, rows in _s("inventory_sections", lambda: _inventory_sections(db, client_id, sections)).items():
        sections[table] = rows

    # PRIVACY-001: nach einem Loeschgesuch gesperrte Nachweise (Sperrarchiv)
    # verlassen das System nicht ueber den Export; die Sektion wird sichtbar
    # als "restricted" ausgewiesen statt still zu fehlen.
    restricted_sections = _apply_privacy_restrictions(db, client_id, sections, section_status)

    manifest = {
        key: (1 if isinstance(value, dict) else len(value))
        for key, value in sections.items()
    }

    return {
        "schema_version": SCHEMA_VERSION,
        "exported_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "client_id": str(client.id),
        "client_number": str(client.client_number),
        "legal_basis": {
            "primary": "DSG Art. 25 (Recht auf Auskunft, Schweiz, in Kraft seit 2023)",
            "supplementary": [
                "FIDLEG Art. 15 (Dokumentationspflicht)",
                "GwG Art. 7 Abs. 3 (Sorgfaltspflicht-Belege, 10 Jahre nach Ende der Geschäftsbeziehung)",
                "OR Art. 958f (Aufbewahrung Bücher und Buchungsbelege, 10 Jahre)",
            ],
            "format": "Maschinenlesbares JSON, UTF-8.",
        },
        "retention_notes": retention_notes(),
        "manifest": manifest,
        "complete": all(status in ("ok", "restricted") for status in section_status.values()),
        "restricted_sections": restricted_sections,
        "section_status": section_status,
        "section_errors": section_errors,
        "sections": sections,
    }


# Exportsektion -> Tabelle des Loeschinventars, wo die Namen abweichen.
_SECTION_TABLES: dict[str, str] = {
    "client": "clients",
    "conflict_of_interest_disclosure": "conflict_of_interest_disclosures",
    "review_trigger": "review_triggers",
    "protocol_baustein_selections": "mandate_baustein_selections",
}


def _apply_privacy_restrictions(
    db: Session, client_id: str, sections: dict[str, Any], section_status: dict[str, str],
) -> dict[str, list[str]]:
    pe = _privacy_erasure()
    evidence_types_for_table = pe.evidence_types_for_table
    restricted_evidence_types = pe.restricted_evidence_types
    reveal_sealed_export_values = pe.reveal_sealed_export_values

    # L2c (H-192, CTO-Entscheid): die Auskunft enthaelt ALLE Personendaten,
    # auch die versiegelten Freitexte -- geoeffnet mit dem Schluessel dieses
    # Kunden, geloeschte als «Gelöscht (DSG).». Nie ein Umschlag im Export.
    reveal_sealed_export_values(db, client_id, sections)
    restricted = restricted_evidence_types(db, client_id=client_id)
    if not restricted:
        return {}
    withheld: dict[str, list[str]] = {}
    for name in list(sections):
        hits = sorted(evidence_types_for_table(_SECTION_TABLES.get(name, name)) & restricted)
        if hits:
            sections[name] = {} if isinstance(sections[name], dict) else []
            section_status[name] = "restricted"
            withheld[name] = hits
    return withheld


# Feste Sektionen (Reihenfolge wie export_client_data); vorher in
# privacy_subject_requests.EXPORT_SECTIONS gepflegt.
FIXED_EXPORT_SECTIONS: tuple[str, ...] = (
    "client", "client_nationalities", "client_opt_history", "client_knowledge", "mandates",
    "risk_assessments", "risk_assessment_answers", "suitability_checks", "target_allocations",
    "recommendation_runs", "recommendation_positions", "recommendation_holdings", "advisory_log",
    "wealth_positions", "cashflows", "wealth_inflows", "goals", "planning_assumptions",
    "contract_documents", "conflict_of_interest_disclosure", "mandate_report_notes",
    "mandate_report_note_versions", "advice_rationales", "risk_override_decisions", "risk_profile_signoffs",
    "goal_revision_decisions", "financial_coverage_attestations", "investment_preference_decisions",
    "review_trigger",
    "strategy_snapshots", "protocol_baustein_selections", "audit_log",
)

# Nie im Export: Zugangsgeheimnisse und Schluesselmaterial (kein Personendatum
# des Kunden im Sinne der Auskunft, sondern Sicherheitsmittel; ihre Herausgabe
# wuerde das Konto bzw. die Versiegelung kompromittieren).
EXPORT_SECRET_TABLES = frozenset({"client_pii_keys"})
EXPORT_SECRET_COLUMNS = frozenset({
    "password_hash", "totp_secret", "totp_recovery_codes", "recovery_codes_json",
    "reset_token_hash", "invite_token_hash", "token_hash", "key_material",
    "totp_last_code_hash", "calendar_feed_token_hash",
    "code_salt", "code_hmac", "nonce",  # Vor-Ort-Signatur: Code-Material einer Herausforderung
})


def _privacy_erasure():
    """Einziger (lazy) Zugang zum Datenschutz-Modul und seinem Loeschinventar
    (Zirkular-Import-Haertung, Architektur-Ratsche: keine weitere Abhaengigkeit)."""
    from services import privacy_erasure

    return privacy_erasure


@functools.lru_cache(maxsize=1)
def inventory_export_sections() -> tuple[str, ...]:
    """H-224: Sektionen, die der Export zusaetzlich aus dem Loeschinventar fuehrt."""
    inventory = _privacy_erasure().inv
    fixed = {_SECTION_TABLES.get(name, name) for name in FIXED_EXPORT_SECTIONS}
    return tuple(sorted(
        t for t in inventory.PERSONAL_DATA_INVENTORY if t not in fixed and t not in EXPORT_SECRET_TABLES
    ))


def all_export_sections() -> tuple[str, ...]:
    """Alle Sektionen in Export-Reihenfolge (feste, dann aus dem Inventar)."""
    return FIXED_EXPORT_SECTIONS + inventory_export_sections()


def _covered_tables(sections: dict[str, Any]) -> set[str]:
    return {_SECTION_TABLES.get(name, name) for name in sections}


def _inventory_sections(db: Session, client_id: str, sections: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    pe = _privacy_erasure()
    inventory = pe.inv
    _primary_key_column = pe._primary_key_column
    covered = _covered_tables(sections)
    scope = pe._ClientScope(db, client_id)
    out: dict[str, list[dict[str, Any]]] = {}
    for table in sorted(inventory.PERSONAL_DATA_INVENTORY):
        if table in covered or table in EXPORT_SECRET_TABLES:
            continue
        pk = _primary_key_column(table)
        ids = scope.row_ids(table) if scope.columns(table) else []
        if not ids or not pk:
            out[table] = []
            continue
        rows = db.execute(
            text(f'SELECT * FROM "{table}" WHERE "{pk}" IN :ids ORDER BY "{pk}"')
            .bindparams(bindparam("ids", expanding=True)),
            {"ids": ids},
        ).mappings().all()
        out[table] = [
            {key: _coerce_jsonable(value) for key, value in row.items() if key not in EXPORT_SECRET_COLUMNS}
            for row in rows
        ]
    return out


# ---------------------------------------------------------------------------
# Serialisierung
# ---------------------------------------------------------------------------

def _serialize_one(row: Any) -> dict[str, Any]:
    """Reflektive Serialisierung eines ORM-Objekts als JSON-faehiges dict.

    Nutzt sqlalchemy.inspect()-Spalten — kein hardcoded Field-Listing.
    Damit neue Spalten automatisch im Export landen.
    """
    if row is None:
        return {}
    from sqlalchemy import inspect

    mapper = inspect(row.__class__)
    out: dict[str, Any] = {}
    for column in mapper.columns:
        value = getattr(row, column.name, None)
        out[column.name] = _coerce_jsonable(value)
    return out


def _serialize_list(rows: list[Any]) -> list[dict[str, Any]]:
    return [_serialize_one(r) for r in rows]


def _coerce_jsonable(value: Any) -> Any:
    """Stellt sicher, dass nur JSON-faehige Primitives durchgehen."""
    if value is None:
        return None
    if isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    # Bytes, Decimal etc. -> str
    return str(value)


# ---------------------------------------------------------------------------
# Sektions-Ausfuehrung mit sichtbarem Fehler-Reporting (PRIV-002)
# ---------------------------------------------------------------------------

# Generische, unbedenkliche Fehlerbeschreibung fuer den Export -- absichtlich
# OHNE Exception-Text/Stacktrace, da der Export einem Kunden (DSG Art. 25)
# oder Berater ausgehaendigt werden kann und keine internen Details (Tabellen-
# namen, Query-Strukturen, Stacktraces) preisgeben soll.
_SECTION_ERROR_MESSAGE = (
    "Sektion konnte nicht geladen werden (interner Fehler bei der "
    "Datenabfrage). Der Export ist dadurch unvollstaendig -- bitte "
    "Support kontaktieren und Export erneut anfordern."
)


def _run_section(
    section_status: dict[str, str],
    section_errors: dict[str, str],
    name: str,
    builder: Any,
) -> Any:
    """Fuehrt eine Sektions-Builder-Funktion aus und protokolliert Erfolg/
    Fehler sichtbar, statt ihn wie vorher lautlos zu verschlucken.

    Die Resilienz bleibt erhalten: ein Fehler in dieser einen Sektion
    crasht weiterhin nicht den gesamten Export (`except Exception` faengt
    ihn weiterhin ab). Neu ist nur, dass der Fehler jetzt im Rueckgabewert
    von `export_client_data` sichtbar wird (`section_status`,
    `section_errors`, `complete`), statt spurlos zu einer leeren Liste zu
    werden, die wie ein vollstaendiger Export aussieht.
    """
    try:
        result = builder()
    except Exception:  # noqa: BLE001 -- bewusst breit, siehe Docstring
        section_status[name] = "error"
        section_errors[name] = _SECTION_ERROR_MESSAGE
        return []
    section_status[name] = "ok"
    return result


# ---------------------------------------------------------------------------
# Query-Helpers (lazy imports, defensive gegen fehlende Tabellen)
# ---------------------------------------------------------------------------

def _collect_mandate_ids(db: Session, client_id: str) -> list[str]:
    from models.mandates import Mandate
    return [
        str(m.id)
        for m in db.query(Mandate)
        .filter(Mandate.client_id == client_id)
        .all()
    ]


def _query_mandates(db: Session, client_id: str) -> list[dict[str, Any]]:
    from models.mandates import Mandate
    rows = (
        db.query(Mandate)
        .filter(Mandate.client_id == client_id)
        .all()
    )
    return _serialize_list(rows)


def _query_client_knowledge(db: Session, client_id: str) -> list[dict[str, Any]]:
    from models.profiling import ClientKnowledge
    rows = (
        db.query(ClientKnowledge)
        .filter(ClientKnowledge.client_id == client_id)
        .all()
    )
    return _serialize_list(rows)


def _query_risk_assessments(db: Session, mandate_ids: list[str]) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.profiling import RiskAssessment
    rows = (
        db.query(RiskAssessment)
        .filter(RiskAssessment.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_risk_assessment_answers(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.profiling import RiskAssessment, RiskAssessmentAnswer
    assessment_ids = [
        str(a.id)
        for a in db.query(RiskAssessment)
        .filter(RiskAssessment.mandate_id.in_(mandate_ids))
        .all()
    ]
    if not assessment_ids:
        return []
    rows = (
        db.query(RiskAssessmentAnswer)
        .filter(RiskAssessmentAnswer.assessment_id.in_(assessment_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_suitability_checks(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.profiling import SuitabilityCheck
    rows = (
        db.query(SuitabilityCheck)
        .filter(SuitabilityCheck.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_target_allocations(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.allocation import TargetAllocation
    rows = (
        db.query(TargetAllocation)
        .filter(TargetAllocation.mandate_id.in_(mandate_ids))
        .all()
    )
    return _with_row_notes(db, "target_allocations", _serialize_list(rows))


def _query_recommendation_runs(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.review import RecommendationRun
    rows = (
        db.query(RecommendationRun)
        .filter(RecommendationRun.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_recommendation_positions(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.review import RecommendationPosition, RecommendationRun
    run_ids = [
        str(r.id)
        for r in db.query(RecommendationRun)
        .filter(RecommendationRun.mandate_id.in_(mandate_ids))
        .all()
    ]
    if not run_ids:
        return []
    rows = (
        db.query(RecommendationPosition)
        .filter(RecommendationPosition.run_id.in_(run_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_recommendation_holdings(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    """2026-09 (PRIV-002-Nachfund): `RecommendationHolding` hat KEINE
    `mandate_id`-Spalte (nur `run_id` -> `RecommendationRun.mandate_id`).
    Die vorherige Filterung auf `RecommendationHolding.mandate_id` warf
    daher IMMER einen `AttributeError`, der vom alten breiten
    `except Exception: return []` lautlos verschluckt wurde -- diese
    Sektion war im DSG-Export faktisch seit jeher immer leer, fuer jeden
    Kunden mit Recommendation-Holdings. Fix: gleiches Join-Muster wie
    `_query_recommendation_positions` (ueber `run_id`)."""
    if not mandate_ids:
        return []
    from models.review import RecommendationHolding, RecommendationRun
    run_ids = [
        str(r.id)
        for r in db.query(RecommendationRun)
        .filter(RecommendationRun.mandate_id.in_(mandate_ids))
        .all()
    ]
    if not run_ids:
        return []
    rows = (
        db.query(RecommendationHolding)
        .filter(RecommendationHolding.run_id.in_(run_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_advisory_log(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.review import AdvisoryLog
    rows = (
        db.query(AdvisoryLog)
        .filter(AdvisoryLog.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_wealth_positions(db: Session, client_id: str) -> list[dict[str, Any]]:
    from models.wealth import WealthPosition
    rows = (
        db.query(WealthPosition)
        .filter(WealthPosition.client_id == client_id)
        .all()
    )
    return _serialize_list(rows)


def _query_cashflows(db: Session, client_id: str) -> list[dict[str, Any]]:
    from models.wealth import Cashflow
    rows = (
        db.query(Cashflow)
        .filter(Cashflow.client_id == client_id)
        .all()
    )
    return _serialize_list(rows)


def _query_wealth_inflows(db: Session, client_id: str) -> list[dict[str, Any]]:
    from models.wealth import WealthInflow
    rows = (
        db.query(WealthInflow)
        .filter(WealthInflow.client_id == client_id)
        .all()
    )
    return _serialize_list(rows)


def _query_goals(db: Session, mandate_ids: list[str]) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.wealth import Goal
    rows = (
        db.query(Goal)
        .filter(Goal.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_planning_assumptions(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.wealth import PlanningAssumption
    rows = (
        db.query(PlanningAssumption)
        .filter(PlanningAssumption.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_contract_documents(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.review import ContractDocument
    rows = (
        db.query(ContractDocument)
        .filter(ContractDocument.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_conflict_disclosures(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.review import ConflictOfInterestDisclosure
    rows = (
        db.query(ConflictOfInterestDisclosure)
        .filter(ConflictOfInterestDisclosure.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_mandate_report_notes(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.review import MandateReportNotes
    rows = (
        db.query(MandateReportNotes)
        .filter(MandateReportNotes.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


# L2c: weitere append-only Nachweise mit versiegelten Freitexten (pii_vault).
_SEALED_EVIDENCE_SECTIONS = (
    "risk_override_decisions", "risk_profile_signoffs", "goal_revision_decisions",
    "financial_coverage_attestations", "investment_preference_decisions",
)


def _query_rows_by_mandate(
    db: Session, table: str, mandate_ids: list[str], order_column: str,
) -> list[dict[str, Any]]:
    """L2c: Zeilen einer Mandats-Evidenztabelle (ohne Modellimport)."""
    if not mandate_ids:
        return []
    rows = db.execute(
        text(f'SELECT * FROM "{table}" WHERE mandate_id IN :ids ORDER BY mandate_id, "{order_column}", id')
        .bindparams(bindparam("ids", expanding=True)),
        {"ids": list(mandate_ids)},
    ).mappings().all()
    return [{key: _coerce_jsonable(value) for key, value in row.items()} for row in rows]


def _query_review_trigger(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.review import ReviewTrigger
    rows = (
        db.query(ReviewTrigger)
        .filter(ReviewTrigger.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_protocol_baustein_selections(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    """2026-07-25 (Generalaudit, Wave-10 DSG-Fork): custom_override_md ist laut
    Modell-Docstring explizit fuer "Klienten-spezifische Erlaeuterung" gedacht --
    fehlte bisher im Auskunfts-Export (DSG Art. 25)."""
    if not mandate_ids:
        return []
    from models.protocol_bausteine import MandateBausteinSelection
    rows = (
        db.query(MandateBausteinSelection)
        .filter(MandateBausteinSelection.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_strategy_snapshots(
    db: Session, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    if not mandate_ids:
        return []
    from models.snapshots import StrategySnapshot
    rows = (
        db.query(StrategySnapshot)
        .filter(StrategySnapshot.mandate_id.in_(mandate_ids))
        .all()
    )
    return _serialize_list(rows)


def _query_audit_log(
    db: Session, client_id: str, mandate_ids: list[str]
) -> list[dict[str, Any]]:
    """Audit-Eintraege die diesen Kunden oder seine Mandate betreffen."""
    from models.review import AuditLog
    from sqlalchemy import or_
    query = db.query(AuditLog).filter(
        or_(
            AuditLog.client_id == client_id,
            AuditLog.mandate_id.in_(mandate_ids) if mandate_ids else False,
        )
    )
    return _serialize_list(query.all())


# H-224: Aufbewahrungshinweise der Inventar-Sektionen -- keine neuen Fristen,
# sondern die bestehenden, geprueften Texte je Nachweisart des Loeschinventars.
_PORTAL_ACCESS_NOTE = (
    "Während des Portalzugangs; danach deaktiviert und gemäss Löschentscheid "
    "behandelt (DSG Art. 6 Abs. 4). Protokolleinträge siehe audit_log."
)
_EVIDENCE_TYPE_NOTES: dict[str, str] = {
    "client_master_data": RETENTION_NOTES["clients"],
    "client_classification": _FIDLEG_DOCUMENTATION,
    "kyc_due_diligence": RETENTION_NOTES["clients"],
    "client_portal_account": _PORTAL_ACCESS_NOTE,
    "mandate_contract": RETENTION_NOTES["contract_documents"],
    "financial_situation": _RELATIONSHIP_EVIDENCE,
    "goals_planning": _RELATIONSHIP_EVIDENCE,
    "risk_profile_evidence": _FIDLEG_DOCUMENTATION,
    "risk_capacity_plausibility_evidence": _FIDLEG_DOCUMENTATION,
    "suitability_evidence": _FIDLEG_DOCUMENTATION,
    "recommendation_evidence": _FIDLEG_DOCUMENTATION,
    "advisory_protocol": _FIDLEG_DOCUMENTATION,
    "audit_trail": RETENTION_NOTES.get("audit_log", ""),
}


def _inventory_retention_note(table: str) -> str:
    inventory = _privacy_erasure().inv
    types = [c.evidence_type for c in inventory.PERSONAL_DATA_INVENTORY[table].categories]
    record = [c.evidence_type for c in inventory.PERSONAL_DATA_INVENTORY[table].categories if not c.columns]
    evidence_type = (record or types)[0]
    return _EVIDENCE_TYPE_NOTES[evidence_type]


@functools.lru_cache(maxsize=1)
def _retention_notes_cached() -> tuple[tuple[str, str], ...]:
    notes = dict(RETENTION_NOTES)
    for table in inventory_export_sections():
        notes.setdefault(table, _inventory_retention_note(table))
    return tuple(notes.items())


def retention_notes() -> dict[str, str]:
    """Aufbewahrungshinweise je Sektion fuer die Auskunft: die festgeschriebenen
    ``RETENTION_NOTES`` (Teil des CH-Referenzpakets, unveraendert) plus die
    Inventar-Sektionen (gepruefte Texte je Nachweisart, keine neuen Fristen)."""
    return dict(_retention_notes_cached())


def __getattr__(name: str):
    # PEP 562: oeffentliche Namen bleiben (lazy berechnet, ohne Import-Zeit-Abhaengigkeit).
    if name == "INVENTORY_EXPORT_SECTIONS":
        return inventory_export_sections()
    raise AttributeError(name)
