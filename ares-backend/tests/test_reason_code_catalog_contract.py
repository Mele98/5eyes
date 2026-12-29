"""K-2 Vertragstest: Reason-Code-Katalog <-> Backend / Monolith / Reporting / PDF.

``core.reason_codes.ReasonCode`` ist das Register aller Reason-Codes. Statisch
(AST fuer Python, Regex fuer JS/TS; kein App-Start, keine DB) wird geprueft:

1. Jeder im Backend erzeugte Reason-Code steht im Katalog.
2. Jeder im Backend ausgewertete Code (inkl. PDF-Erzeugung) steht im Katalog.
3. Jeder Code, den der Monolith (``ares.html`` + Begleit-JS) oder das
   Reporting (``reporting/src``, ohne Tests) auswertet, steht im Katalog UND
   wird vom Backend erzeugt (sonst: toter Frontend-Zweig).
4. Der Katalog enthaelt nur Codes, die das Backend erzeugt oder auswertet
   (Werte 1:1, nichts erfunden).
5. Nicht statisch aufloesbare Erzeugungsstellen sind eine bekannte, gepruefte
   Liste; neue dynamische Stellen muessen hier bewusst eingetragen werden.

Die Extraktion steht in ``reason_code_contract_support.py``; Positiv-
kontrollen auf Mini-Quellen belegen, dass jede Erkennungsregel greift.
"""
from __future__ import annotations

import json
import sys
import textwrap
from collections import Counter
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
TESTS_ROOT = Path(__file__).resolve().parent
for _p in (BACKEND_ROOT, TESTS_ROOT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

import reason_code_contract_support as rc  # noqa: E402
from core.reason_codes import DomainError, ReasonCode  # noqa: E402

CATALOG = {m.value for m in ReasonCode}

# Bekannte, nicht statisch aufloesbare Erzeugungsstellen:
# (Datei, Funktion, Ausdruck) -> Anzahl Zeilen mit genau diesem Ausdruck.
# Ueberwiegend Durchreichungen (Code einer gefangenen Exception, Parameter,
# Werte aus Provider-Antworten oder gespeicherten Ergebnissen). Die dahinter
# liegenden Literale sind ueber ihre Ursprungsstelle im Katalog. Schluessel
# mit Funktion und Anzahl: eine neue dynamische Stelle mit gleichem Text
# (andere Funktion oder zusaetzliche Zeile) faellt auf (K-2-Review N1).
KNOWN_UNRESOLVED: dict[tuple[str, str, str], int] = {
    # H-314 W4-1: die Zellen der hypothetischen Szenarien reichen den Grund
    # ihrer Seite bzw. ihres Szenarios weiter (Erzeugung in factor_stress_block
    # ._scope / compute_factor_stress / _hypothetical_stress_block, dort statisch).
    ('services/depot_check.py', '_fs_not_shown', 'reason_code'): 1,
    ('services/depot_check.py', 'factor_stress_block', 'ist_code'): 1,
    ('services/depot_check.py', 'factor_stress_block', 'soll_code'): 1,
    # H-226 B6: die Vorschau gibt den je Satz gespeicherten Code nur wieder
    # (erzeugt in services/import_jobs._plan, dort statisch katalogisiert).
    ('services/import_jobs.py', 'job_payload', 'r.planned_reason'): 1,
    ('services/import_jobs.py', 'job_payload', 'r.applied_reason'): 1,
    # ... und reicht Codes gefangener DomainError (Kernel, Zuordnung) weiter.
    ('services/import_jobs.py', '_plan', 'str(exc.reason_code)'): 1,
    ('services/import_jobs.py', '_plan', 'code'): 1,
    # H-226 B3b: der SCIM-Fehlerkoerper reicht den Code eines bereits geworfenen
    # ScimError nur weiter (Codes an ihren Erzeugungsstellen katalogisiert).
    ('services/scim_provisioning.py', 'ScimError.body', 'self.reason_code'): 1,
    # H-226 B5a: der RFC-9457-Problemkoerper unter /api/v1 reicht den Code eines
    # bereits geworfenen DomainError/HTTPException weiter; HTTP_<status> nur fuer
    # Framework-Fehler ohne eigenen Code.
    ('routers/api_v1.py', 'ProblemRoute._handler', "str(code or f'HTTP_{exc.status_code}')"): 1,
    ('routers/api_v1.py', 'ProblemRoute._handler', 'str(exc.reason_code)'): 1,
    ('routers/api_v1.py', 'problem_response', 'reason_code'): 1,
    # S4b (H-208 / C-H207-06): Durchreichung eines Startgrunds aus der
    # geschlossenen Allowlist core/startup_status.STARTUP_REASONS (alle Codes
    # katalogisiert; Gleichlauf Python/Desktop: test_h208_s4b_startup_status.py).
    ('config.py', '_apply_packaged_db_key_at_import', 'exc.startup_reason_code'): 1,
    ('config.py', 'require_packaged_database', "str(state.get('reason_code') or 'PACKAGED_DB_UNENCRYPTED_REFUSED')"): 1,
    ('config.py', 'write_startup_failure_status', '_startup_status.startup_reason_for(exc)'): 1,
    # H-217 C-G1-02: Durchreichung der zwei katalogisierten Startgruende des
    # Anmeldeschluessels (gleiches Muster wie der Datenbankschluessel oben).
    ('config.py', '_apply_packaged_secret_key_at_import', 'exc.startup_reason_code'): 1,
    ('config.py', 'require_packaged_secret_key', "str(state.get('reason_code') or 'PACKAGED_SECRET_KEY_UNAVAILABLE')"): 1,
    ('core/startup_status.py', 'build_startup_status', 'code'): 1,
    # C-COMP-02: Durchreichungen der katalogisierten Befundcodes aus dem Blatt
    # core/product_evidence.py (Abbildung: product_eligibility._evidence_reason,
    # Deckung: test_c_comp_02_product_evidence.py) bzw. der Code der Sperre im Audit.
    ('core/product_evidence.py', 'ProductEvidenceDefect.as_dict', 'self.code'): 1,
    ('routers/review.py', '_audit', 'exc.reason_code'): 1,
    ('services/product_eligibility.py', 'close_product_evidence_item', 'reason'): 1,
    ('services/advisory_decision_envelope.py', 'seal_advisory_envelope', 'ReasonCode(evidence_defect.code)'): 1,
    ('services/recommendation_release_gate.py', '_assert_product_evidence_release', 'ReasonCode(defect.code)'): 1,
    # CCX-P4: Durchreichungen katalogisierter Codes (Publikationsstatus der
    # gepruefte Grund bzw. der Code der Ablehnung im Audit).
    ('routers/allocation.py', 'get_advisory_report', 'state.reason_code'): 1,
    ('services/allocation_publication_gate.py', '_reject', 'code.value'): 1,
    # CCX-P5: Durchreichungen katalogisierter Codes im Kanal-Gate (P4-Status-
    # grund, FX-Befund, Signatur-/Handoff-Code des Aufrufers).
    ('services/allocation_publication_gate.py', '_channel_blocked', "str(getattr(code, 'value', code))"): 1,
    ('services/allocation_publication_gate.py', 'require_channel_envelope', 'code'): 2,
    # H-215 C-H215-960-01: die Bereitschaftsanzeige reicht den Code der belegten
    # Kundenausschluss-Pruefung (CustomerExclusionEvidence.raise_if_uncovered,
    # katalogisierte DomainError-Codes) unveraendert durch -- kein eigener Produzent.
    ('routers/review.py', '_universe_readiness', 'code'): 1,
    # N-925-07: Abbildung der zwei katalogisierten Engine-Codes (Mapping-Tabelle).
    ('core/middleware.py', 'typed_engine_error', 'code'): 1,
    # P5b / N-925R-01: Kundenportal reicht den Kanal-Code ins Audit durch (Kunde neutral).
    ('routers/client_portal.py', '_assert_portal_report_releasable', 'str(decision.reason_code)'): 1,
    # P5b / N-925-04: Anzeige des Kanal-Grunds im Envelope-Bezug (kein Produzent).
    ('services/allocation_publication_gate.py', 'decision_envelope_reference',
     'None if decision.ok else decision.reason_code'): 1,
    # H10 Nachtrag 1: Durchreichungen bereits katalogisierter Codes (Gate-Ergebnis
    # PROCESSING_ACTIVITY_* bzw. gespeicherter EGRESS_*-Code im Protokoll).
    ('routers/privacy.py', 'list_egress_events', 'r.reason_code'): 1,
    ('services/dsg_governance.py', 'sink', "str(item['reason_code'])"): 1,
    ('services/privacy_subject_requests.py', 'build_export', "open_rows[0]['reason_code']"): 1,
    ('services/privacy_subject_requests.py', 'build_export', "r['reason_code']"): 1,
    # H10 Nachtrag 3: Sperrgrund je Kanal (EGRESS_* aus Freigabe bzw. Owner-Sperre).
    ('services/dsg_governance.py', 'egress_status', 'code'): 1,
    ('core/reason_codes.py', 'DomainError.__init__',
     'reason_code.value if isinstance(reason_code, ReasonCode) else reason_code'): 1,
    ('core/reason_codes.py', 'DomainError.as_detail',
     'self.reason_code'): 1,
    ('routers/client_portal.py', '_assert_portal_report_releasable',
     "str(detail.get('reason_code') or 'RELEASE_BLOCKED')"): 1,
    ('routers/review.py', 'finalize_recommendation',
     "retro_block['reason_code']"): 2,
    ('services/recommendation_release_gate.py', 'assert_retrocession_release_eligible',
     'reason_code'): 1,
    ('routers/onsite_signature.py', '_release_gates',
     "str(detail.get('reason_code') or 'RELEASE_BLOCKED')"): 1,
    ('routers/eligibility_overrides.py', '_conflict',
     'exc.code'): 1,
    ('routers/eligibility_overrides.py', 'approve_eligibility_override',
     'exc'): 1,
    ('routers/eligibility_overrides.py', 'request_eligibility_override',
     'exc'): 1,
    ('routers/onsite_signature.py', '_view',
     'e.reason_code'): 1,
    ('routers/onsite_signature.py', 'onsite_abort',
     'body.reason_code'): 1,
    ('routers/review.py', 'finalize_recommendation',
     'cma_policy_block[0]'): 1,
    ('routers/review.py', 'finalize_recommendation',
     'structured_reason'): 1,
    ('services/advisory_report.py', '_build_performance_attribution',
     'resolution.reason_code'): 1,
    ('services/cma_valuation_hold.py', 'assert_allocation_cma_without_adr12a_hold',
     'reason_code'): 1,
    ('services/house_matrix_benchmark.py', '_unavailable',
     'reason_code'): 1,
    ('services/house_matrix_benchmark.py', 'resolve_depotcheck_benchmark',
     'str(resolution.reason_code)'): 1,
    ('services/onsite_signature/service.py', '_new_event',
     'reason_code'): 1,
    ('services/onsite_signature/service.py', 'abort_transaction',
     'reason_code'): 1,
    ('services/onsite_signature/service.py', 'deliver_customer_copy',
     'reason'): 2,
    ('services/onsite_signature/service.py', 'issue_customer_challenge',
     'None if delivered else result.reason_code or DELIVERY_PROOF_MISSING'): 1,
    ('services/onsite_signature/service.py', 'issue_customer_challenge',
     'event.reason_code'): 1,
    ('services/product_eligibility_override.py', 'override_evidence_hash',
     'row.reason_code'): 1,
    # E2a: Durchreichung der Literale aus core/sustainability_preference.py::
    # release_violation/document_violation (SUSTAINABILITY_PREFERENCE_STALE/
    # _UNREADABLE, SUSTAINABILITY_DOCUMENT_OUTDATED/_UNBOUND, alle im Katalog).
    ('services/recommendation_release_gate.py', '_preference_block',
     'code'): 1,
    ('services/risk_capacity_evaluation_snapshot.py', 'replay_snapshot',
     "stored_result.get('reason_code')"): 1,
    ('services/risk_capacity_evaluation_snapshot.py', 'structured_result',
     "result.get('reason_code')"): 1,
    ('services/risk_capacity_plausibility.py', 'audit_payload',
     "result.get('reason_code')"): 1,
    ('services/risk_capacity_plausibility_report.py', 'compact_view',
     "result.get('reason_code')"): 1,
    ('services/suitability_cap_check.py', '_unavailable',
     'reason_code'): 1,
    ('services/suitability_cap_check.py', 'evaluate_house_matrix_cap',
     'resolution.reason_code'): 1,
    # C-890-01: Durchreichungen des Wiedervorlage-Codes aus der Policy-
    # Aufloesung (resolve_kyc_review_policy). Der Wertebereich ist geschlossen:
    # genau die Schluessel von recommendation_release_gate._REVIEW_MESSAGES,
    # jeder davon im Katalog (tests/test_c890_01_kyc_review_policy.py::
    # test_reason_codes_are_in_the_catalog).
    ('routers/clients.py', '_kyc_review_detail', 'code'): 2,
    ('routers/review.py', 'activate_kyc_review_policy', "head['reason_code']"): 2,
    ('routers/review.py', 'list_kyc_review_policies', "current['reason_code']"): 1,
    ('services/recommendation_release_gate.py', '_finding', 'reason_code'): 1,
    ('services/recommendation_release_gate.py', '_review_finding', 'reason_code'): 1,
    ('services/recommendation_release_gate.py', 'kyc_review_findings', "current['reason_code']"): 2,
    ('services/recommendation_release_gate.py', 'kyc_review_status', 'first'): 1,
    # C-890-01 Nachtrag 3: Kundenportal protokolliert den ersten Finding-Code
    # der Wiedervorlage-Sperre (Wertebereich wie oben, geschlossen).
    ('routers/client_portal.py', '_assert_portal_report_releasable', "str(detail['finding_codes'][0])"): 1,
    # K-49 (Codex H-287): der Demo-Fall reicht den Code eines bereits typisierten
    # Fachkonflikts (ReasonCodedConflictError.http_detail(), Codes an ihren
    # Erzeugungsstellen in services/preference_snapshot katalogisiert) unveraendert weiter.
    ('services/foundation_example.py', 'upsert_foundation_example_case', "str(detail['reason_code'])"): 1,
    # H-314 W4-2: unter der Mindestdauer (BT-08) uebernehmen die relativen
    # Kennzahlen den Code des bestehenden Kennzahlenstatus (metrics_status,
    # dort statisch katalogisiert) fuer Kennzahl und Information Ratio.
    ('services/backtest_strategy.py', '_relative_with_texts', "status.get('reason_code')"): 2,
}


@pytest.fixture(scope="module")
def backend() -> rc.Extraction:
    return rc.extract_backend()


@pytest.fixture(scope="module")
def monolith() -> dict[str, set[str]]:
    return rc.extract_monolith()


@pytest.fixture(scope="module")
def reporting() -> dict[str, set[str]]:
    return rc.extract_reporting()


def _sites(sites, missing: set[str]) -> str:
    return "\n".join(f"  {s.value}  ({s.path}:{s.line})" for s in sites if s.value in missing)


# --------------------------------------------------------------------------
# Katalog selbst
# --------------------------------------------------------------------------


def test_catalog_is_a_str_enum_with_unique_canonical_members():
    values = [m.value for m in ReasonCode]
    assert len(values) == len(set(values))
    for m in ReasonCode:
        assert isinstance(m.value, str) and m.value
        assert m.name == "".join(c if c.isalnum() else "_" for c in m.value).strip("_").upper()
        # StrEnum: Formatierung/Vergleich/JSON wie der rohe String.
        assert m == m.value and f"{m}" == m.value and json.dumps(m) == json.dumps(m.value)


def test_catalog_module_is_sorted_and_free_of_fastapi():
    src = (BACKEND_ROOT / "core" / "reason_codes.py").read_text(encoding="utf-8")
    assert "fastapi" not in src.split('"""', 2)[2]
    names = [m.name for m in ReasonCode]
    assert names == sorted(names)


# --------------------------------------------------------------------------
# Backend <-> Katalog
# --------------------------------------------------------------------------


def test_every_backend_produced_code_is_in_catalog(backend):
    missing = backend.produced_codes() - CATALOG
    assert not missing, "Reason-Codes fehlen im Katalog core/reason_codes.py:\n" + _sites(backend.produced, missing)


def test_every_backend_consumed_code_incl_pdf_is_in_catalog(backend):
    missing = backend.consumed_codes() - CATALOG
    assert not missing, "Ausgewertete Codes fehlen im Katalog:\n" + _sites(backend.consumed, missing)
    assert backend.consumed_codes(pdf_only=True) <= CATALOG


def test_catalog_has_no_invented_codes(backend):
    dead = CATALOG - backend.produced_codes() - backend.consumed_codes()
    assert not dead, f"Katalog enthaelt Codes, die das Backend weder erzeugt noch auswertet: {sorted(dead)}"


def _unresolved_diff(keys, known: dict[tuple[str, str, str], int]) -> tuple[list, list]:
    """(neu/mehr, erledigt/weniger) zwischen gefundenen Stellen und ``known``."""
    current = Counter(keys)
    new = sorted(f"{k[0]}::{k[1]}: {k[2]}  ({n} statt {known.get(k, 0)})"
                 for k, n in current.items() if n > known.get(k, 0))
    gone = sorted(f"{k[0]}::{k[1]}: {k[2]}  ({current.get(k, 0)} statt {n})"
                  for k, n in known.items() if current.get(k, 0) < n)
    return new, gone


def test_unresolved_producer_sites_are_known(backend):
    new, gone = _unresolved_diff(backend.unresolved_keys, KNOWN_UNRESOLVED)
    assert not new, (
        "Neue nicht statisch aufloesbare reason_code-Stelle(n). Literal/Konstante verwenden "
        "oder bewusst in KNOWN_UNRESOLVED aufnehmen:\n  " + "\n  ".join(new)
    )
    assert not gone, "KNOWN_UNRESOLVED enthaelt erledigte Stellen (entfernen):\n  " + "\n  ".join(gone)


def _mini_backend(tmp_path: Path, extra: str = "") -> Path:
    root = tmp_path / "backend"
    for rel in ("core/reason_codes.py", "services/cma_valuation_hold.py"):
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text((BACKEND_ROOT / rel).read_text(encoding="utf-8") + (
            extra if rel.endswith("cma_valuation_hold.py") else ""), encoding="utf-8")
    return root


def _known_for(rel: str) -> dict[tuple[str, str, str], int]:
    return {k: n for k, n in KNOWN_UNRESOLVED.items() if k[0] == rel}


def test_negative_control_new_dynamic_domain_error_in_cma_valuation_hold_is_red(tmp_path):
    rel = "services/cma_valuation_hold.py"
    clean = rc.extract_backend(_mini_backend(tmp_path / "a"))
    keys = [k for k in clean.unresolved_keys if k[0] == rel]
    assert _unresolved_diff(keys, _known_for(rel)) == ([], [])  # unveraendert: gruen
    extra = textwrap.dedent(
        """

        def _new_dynamic_block(cma):
            # gleicher Ausdruckstext wie die bekannte Stelle, andere Funktion
            reason_code = cma.get("hold_reason")
            raise DomainError(reason_code, "Hold", http_status=409)
        """
    )
    mutated = rc.extract_backend(_mini_backend(tmp_path / "b", extra))
    keys = [k for k in mutated.unresolved_keys if k[0] == rel]
    new, _ = _unresolved_diff(keys, _known_for(rel))
    # vorher maskiert: Schluessel "Datei: reason_code" existierte schon
    assert f"{rel}::_new_dynamic_block: reason_code  (1 statt 0)" in new, new


def test_negative_control_same_expression_twice_is_counted(tmp_path):
    rel = "services/cma_valuation_hold.py"
    extra = textwrap.dedent(
        """

        def _new_double_block(cma, strict):
            reason_code = cma.get("hold_reason")
            if strict:
                raise DomainError(reason_code, "Hold", http_status=409)
            raise DomainError(reason_code, "Hold", http_status=422)
        """
    )
    mutated = rc.extract_backend(_mini_backend(tmp_path, extra))
    keys = [k for k in mutated.unresolved_keys if k[0] == rel]
    new, _ = _unresolved_diff(keys, _known_for(rel))
    assert f"{rel}::_new_double_block: reason_code  (2 statt 0)" in new, new


def test_onsite_signature_constants_come_from_catalog():
    from services.onsite_signature import service as svc

    names = [n for n in dir(svc) if n.isupper() and isinstance(getattr(svc, n), str)]
    codes = {getattr(svc, n) for n in names} & CATALOG
    assert len(codes) == 33
    for n in names:
        v = getattr(svc, n)
        if v in CATALOG:
            assert type(v) is str, n  # reine str, kein Enum-Mitglied (Persistenz/Hash unveraendert)
    assert svc.ABORT_REASONS == frozenset({"OFFLINE_ABORT", "CUSTOMER_DECLINED", "ADVISOR_CANCELLED"})
    assert issubclass(svc.OnsiteSignatureError, DomainError)


# --------------------------------------------------------------------------
# Frontend / Reporting <-> Katalog
# --------------------------------------------------------------------------


def test_monolith_evaluated_codes_exist(monolith, backend):
    found, prefixes = rc.split_prefixes(set().union(*monolith.values()) if monolith else set())
    assert found, "Extraktion fand im Monolith keine Codes (Regel kaputt?)"
    for prefix in sorted(prefixes):
        assert any(c.startswith(prefix) for c in backend.produced_codes() & CATALOG), (
            f"Monolith prueft Praefix {prefix!r}, das kein erzeugter Katalog-Code hat"
        )
    missing = found - CATALOG
    assert not missing, f"Monolith wertet Codes aus, die nicht im Katalog stehen: {sorted(missing)}"
    assert found <= backend.produced_codes(), sorted(found - backend.produced_codes())


def test_reporting_evaluated_codes_exist(reporting, backend):
    found, prefixes = rc.split_prefixes(set().union(*reporting.values()) if reporting else set())
    assert found, "Extraktion fand im Reporting keine Codes (Regel kaputt?)"
    for prefix in sorted(prefixes):
        assert any(c.startswith(prefix) for c in backend.produced_codes() & CATALOG), (
            f"Reporting prueft Praefix {prefix!r}, das kein erzeugter Katalog-Code hat"
        )
    missing = found - CATALOG
    assert not missing, f"Reporting wertet Codes aus, die nicht im Katalog stehen: {sorted(missing)}"
    assert found <= backend.produced_codes(), sorted(found - backend.produced_codes())


def test_known_frontend_evaluations_are_seen(monolith, reporting):
    """Positivkontrolle gegen eine stumm gewordene Extraktion."""
    mono = set().union(*monolith.values())
    rep = set().union(*reporting.values())
    assert {"RISK_BUDGET_VIOLATED", "PENSION_SOURCE_LINKED", "NO_HOLDINGS_CONFIRMATION_REQUIRED"} <= mono
    assert "NO_CURRENT_RISK_ASSESSMENT" in rep
    assert "string" not in rep  # typeof-Pruefung ist kein Code


# --------------------------------------------------------------------------
# Positivkontrollen der Backend-Extraktion (Mini-Backend)
# --------------------------------------------------------------------------


def _write(root: Path, rel: str, body: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(body).lstrip("\n"), encoding="utf-8")


def test_backend_extraction_rules_each_detect_a_code(tmp_path):
    root = tmp_path / "backend"
    _write(root, "services/__init__.py", "")
    _write(root, "services/consts.py", 'IMPORTED = "C_IMPORTED"\n')
    _write(root, "services/errors.py", """
        class MyError(Exception):
            def __init__(self, reason_code, message, *, status=409):
                self.reason_code = reason_code

        class KwError(Exception):
            def __init__(self, message, *, reason_code):
                self.reason_code = reason_code

        class Child(MyError):
            pass

        class CodeHolder(Exception):
            def __init__(self, code):
                self.code = code
    """)
    _write(root, "services/a.py", """
        from services.consts import IMPORTED
        from services.errors import Child, CodeHolder, KwError, MyError
        LOCAL = "C_MODULE_CONST"

        def kw():
            return dict(reason_code="C_KWARG")

        def dct():
            return {"reason_code": "C_DICT"}

        def positional():
            raise MyError(LOCAL, "x")

        def inherited():
            raise Child(IMPORTED, "x")

        def conditional(flag):
            return {"reason_code": "C_IF_A" if flag else "C_IF_B"}

        def default(x):
            return {"reason_code": x or "C_OR_DEFAULT"}

        def findings():
            return [("C_TUPLE", "msg")]

        def unpack():
            code, _msg = findings()[0]
            return {"reason_code": code}

        def helper(reason_code):
            return {"reason_code": reason_code}

        def caller():
            return helper("C_VIA_PARAM")

        def fstring():
            try:
                raise KwError("x", reason_code="C_INNER")
            except KwError as exc:
                return {"reason_code": f"pre_{exc.reason_code}"}

        def consumer(d):
            if d["reason_code"] in {"C_CONSUMED"}:
                return 1
    """)
    ex = rc.extract_backend(root)
    produced = ex.produced_codes()
    for code in ("C_KWARG", "C_DICT", "C_MODULE_CONST", "C_IMPORTED", "C_IF_A", "C_IF_B",
                 "C_OR_DEFAULT", "C_TUPLE", "C_VIA_PARAM", "C_INNER", "pre_C_INNER"):
        assert code in produced, (code, sorted(produced))
    assert ex.consumed_codes() == {"C_CONSUMED"}


def test_frontend_extraction_rules_each_detect_a_code():
    js = textwrap.dedent("""
        var HINTS={
          A_MAP:'Text, mit Komma: und Doppelpunkt',
          'B_MAP':'x'
        };
        var NO_HOLD='C_CONST';
        function f(d){
          if(HINTS[d.reason_code]) return 1;
          if(d.reason_code==='D_CMP') return 2;
          if('E_REV'===d.reason_code) return 3;
          if(d.reason_code===NO_HOLD) return 4;
          if(typeof d.reason_code==='string') return 5;
          switch(d.reason_code){
            case 'F_CASE': return 6;
          }
        }
    """)
    assert rc.extract_frontend_text(js) == {"A_MAP", "B_MAP", "C_CONST", "D_CMP", "E_REV", "F_CASE"}


@pytest.mark.parametrize(
    "js,expected",
    [
        ("if(['G_INC','H_INC'].includes(d.reason_code)) go();", {"G_INC", "H_INC"}),
        ("if (d['reason_code'] === 'I_BRACKET') go();", {"I_BRACKET"}),
        ('if ("J_BRACKET_REV" !== d["reasonCode"]) go();', {"J_BRACKET_REV"}),
        ("const rc = resp.detail.reason_code;\nif (rc === 'K_ALIAS') go();", {"K_ALIAS"}),
        ("const { reason_code: code } = d;\nswitch (code) {\n case 'L_ALIAS_CASE': go();\n}",
         {"L_ALIAS_CASE"}),
        ("let rc = d?.reason_code || '';\nif (['M_ALIAS_INC'].includes(rc)) go();", {"M_ALIAS_INC"}),
        ("if (d.reason_code.startsWith('CMA_')) go();", {"CMA_*"}),
        ("if (d.reason_code?.startsWith('ONSITE_')) go();", {"ONSITE_*"}),
        ("if (typeof d['reason_code'] === 'string') go();", set()),
    ],
    ids=["includes_literal_array", "bracket_compare", "bracket_compare_reverse", "alias_compare",
         "destructured_alias_switch", "alias_includes", "starts_with", "optional_starts_with",
         "typeof_bracket_is_no_code"],
)
def test_frontend_extraction_n1b_forms(js, expected):
    """K-2-Review N1b: weitere Auswertungsformen werden erkannt (Negativkontrollen:
    vor der Erweiterung lieferte jede dieser Zeilen eine leere Menge)."""
    assert rc.extract_frontend_text(js) == expected


def test_frontend_prefix_without_produced_code_is_red(backend):
    found, prefixes = rc.split_prefixes(
        rc.extract_frontend_text("if (d.reason_code.startsWith('NO_SUCH_PREFIX_')) x();")
    )
    assert found == set() and prefixes == {"NO_SUCH_PREFIX_"}
    assert not any(c.startswith("NO_SUCH_PREFIX_") for c in backend.produced_codes())


# --------------------------------------------------------------------------
# K-2b: Services werfen strukturierte Fehler nur noch als DomainError
# --------------------------------------------------------------------------


def _structured_http_exceptions_in_services() -> list[str]:
    import ast

    hits = []
    for path in sorted((BACKEND_ROOT / "services").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", None))
                    == "HTTPException"):
                continue
            for kw in node.keywords:
                if kw.arg == "detail" and isinstance(kw.value, ast.Dict) and any(
                    isinstance(k, ast.Constant) and k.value == "reason_code" for k in kw.value.keys
                ):
                    hits.append(f"{path.relative_to(BACKEND_ROOT).as_posix()}:{node.lineno}")
    return hits


def test_services_raise_structured_errors_only_as_domain_error():
    hits = _structured_http_exceptions_in_services()
    assert not hits, "HTTPException mit reason_code-Detail in services/ -> DomainError verwenden:\n  " + "\n  ".join(hits)


def test_structured_http_exception_scan_detects_a_hit(tmp_path, monkeypatch):
    """Positivkontrolle fuer den Scan oben."""
    probe = tmp_path / "services" / "probe.py"
    probe.parent.mkdir(parents=True)
    probe.write_text('from fastapi import HTTPException\n'
                     'raise HTTPException(status_code=409, detail={"reason_code": "X", "message": "m"})\n',
                     encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "BACKEND_ROOT", tmp_path)
    assert _structured_http_exceptions_in_services() == ["services/probe.py:2"]
