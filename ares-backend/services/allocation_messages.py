"""Stage 4 Foundation: Konflikt-Messages-Konstanten + Formatter.

Single Source of Truth für die advisor- und kundentauglichen Texte der
Allocation-Engine-Konflikt-/Hinweismeldungen. Sprachlich abgesichert gegen
verbotene Formulierungen (keine Aufforderung zur Risikoerhöhung, keine
Garantieversprechen, keine Marketing-Superlative).

Codex (Stage 4): nutzt MESSAGE_TEMPLATES + format_message() für die
Klassifizierungs-Funktion classify_messages(allocation, achievability,
optimization_status, mandate, assessment) → list[dict]. Diese Funktion
ist hier NICHT implementiert — sie ist Codex' Stage 4 Aufgabe.

Quelle: docs/planning/2026-05-23-stochastic-ux-and-messages-spec.md §1.
"""
from __future__ import annotations

from typing import Any

from core.presentation_rounding import format_bps_as_probability, probability_bps


# --------------------------------------------------------------------------
# Code-Konstanten (stabil über Backend/Frontend/PDF)
# --------------------------------------------------------------------------

OK_COMFORTABLE = "OK_COMFORTABLE"
OK_TIGHT = "OK_TIGHT"
CONFLICT_PROFILE_LIMITS = "CONFLICT_PROFILE_LIMITS"
CONFLICT_GOAL_INCOMPATIBLE = "CONFLICT_GOAL_INCOMPATIBLE"
# GOAL-ACHIEVABILITY-ATTRIBUTION-001: mehrere bindende Ziele scheitern am
# SELBEN Engpass (gleiche failure_event_id) -- das ist EIN Konflikt, kein
# Mehrzielkonflikt zwischen unabhaengigen Ursachen.
CONFLICT_SHARED_BOTTLENECK = "CONFLICT_SHARED_BOTTLENECK"
CONFLICT_DATA_INSUFFICIENT = "CONFLICT_DATA_INSUFFICIENT"
# H285-02: die Liquiditaetsreserve beansprucht das ganze Beratungsvermoegen
# (Strategiebasis 0). Ursache ist die Reserve, nicht ein Ziel.
CONFLICT_RESERVE_EXCEEDS_WEALTH = "CONFLICT_RESERVE_EXCEEDS_WEALTH"
# B7 (Codex H-285/H-287): Reserve GLEICH dem Beratungsvermoegen ist kein
# "uebersteigt"/"hoeher als" -- eigener Code mit eigenem Wortlaut.
CONFLICT_RESERVE_BINDS_ALL_WEALTH = "CONFLICT_RESERVE_BINDS_ALL_WEALTH"
WARN_FALLBACK = "WARN_FALLBACK"
WARN_OVERRIDE = "WARN_OVERRIDE"
WARN_BAND_OUTSIDE_HOUSE_MATRIX = "WARN_BAND_OUTSIDE_HOUSE_MATRIX"
WARN_GLOBAL_CAP_CLAMP = "WARN_GLOBAL_CAP_CLAMP"
# AUDIT-2026-11 A1: ein explizites Berater-Ziel (bands.<bucket>.target_bps)
# konnte nicht exakt umgesetzt werden (Bandrand, uebrige Grenzen, Reserve).
WARN_TARGET_ADJUSTED = "WARN_TARGET_ADJUSTED"
# H-859-3 (Pruefrunde #859): der Risikobudget-Fallback setzt ein explizites
# Berater-Ziel auf die Bandbreiten-Mitte des Risikoprofils zurueck.
WARN_TARGET_FALLBACK_RESET = "WARN_TARGET_FALLBACK_RESET"
# Live-Test 04 / M3: Mandatsbandbreite ausserhalb der Hausmatrix ohne
# tragfaehige Begruendung -- die Freigabe ist blockiert (routers/review.py).
CONFLICT_BAND_REASON_MISSING = "CONFLICT_BAND_REASON_MISSING"
# Delta-Pruefung #859 D-2/E-2: Liquiditaetsband systembedingt ueber das
# Hausmatrix-Maximum erweitert (Mindestliquiditaet/Zielreserve, AA-7.2).
# Severity warning OHNE Aktion, damit der Berater sie im Banner sieht
# (die Banner zeigen nur conflict/warning).
WARN_LIQUIDITY_BAND_SYSTEM_EXTENDED = "WARN_LIQUIDITY_BAND_SYSTEM_EXTENDED"
# F-1 (Pruefrunde #859): unterhalb der Wesentlichkeitsschwelle nur Info
# (kein Banner); ab der Schwelle WARN_LIQUIDITY_BAND_SYSTEM_EXTENDED.
INFO_LIQUIDITY_BAND_SYSTEM_EXTENDED = "INFO_LIQUIDITY_BAND_SYSTEM_EXTENDED"

ALL_CODES: tuple[str, ...] = (
    OK_COMFORTABLE,
    OK_TIGHT,
    CONFLICT_PROFILE_LIMITS,
    CONFLICT_GOAL_INCOMPATIBLE,
    CONFLICT_SHARED_BOTTLENECK,
    CONFLICT_DATA_INSUFFICIENT,
    CONFLICT_RESERVE_EXCEEDS_WEALTH,
    CONFLICT_RESERVE_BINDS_ALL_WEALTH,
    WARN_FALLBACK,
    WARN_OVERRIDE,
    WARN_BAND_OUTSIDE_HOUSE_MATRIX,
    WARN_GLOBAL_CAP_CLAMP,
    WARN_TARGET_ADJUSTED,
    WARN_TARGET_FALLBACK_RESET,
    CONFLICT_BAND_REASON_MISSING,
    WARN_LIQUIDITY_BAND_SYSTEM_EXTENDED,
    INFO_LIQUIDITY_BAND_SYSTEM_EXTENDED,
)

# Severities mappen auf die Frontend-Render-Klassen aus der UX-Spec §1.1.
SEVERITY_INFO = "info"
SEVERITY_WARNING = "warning"
SEVERITY_CONFLICT = "conflict"


# --------------------------------------------------------------------------
# Templates — sprachlich final, Placeholder via {curly}
# --------------------------------------------------------------------------

MESSAGE_TEMPLATES: dict[str, dict[str, Any]] = {
    OK_COMFORTABLE: {
        "severity": SEVERITY_INFO,
        "title": "Alle Ziele komfortabel erreichbar",
        "body_advisor": (
            "Die optimierte Allokation erreicht alle harten und primären Ziele mit "
            "einer Wahrscheinlichkeit von 80% oder höher innerhalb des dokumentierten "
            "Risikoprofils."
        ),
        "body_client": (
            "Ihre Ziele sind innerhalb des für Sie passenden Risikorahmens komfortabel "
            "erreichbar."
        ),
        "actions": (),
    },
    OK_TIGHT: {
        "severity": SEVERITY_WARNING,
        "title": "Ziel knapp erreichbar",
        "body_advisor": (
            "«{goal_label}» hat eine Eintrittswahrscheinlichkeit von {prob} — "
            "über der 50%-Schwelle, aber unter dem komfortablen Niveau von 80%. "
            "Hebel: Sparrate, Horizont, Zielbetrag, Hardness-Priorisierung."
        ),
        "body_client": (
            "Ihr Ziel «{goal_label}» ist erreichbar, aber mit {prob} knapper. "
            "Eine höhere Sparrate, ein längerer Horizont oder eine kleinere Zielsumme "
            "würden die Sicherheit erhöhen."
        ),
        "actions": ("increase_savings", "extend_horizon", "adjust_goal"),
    },
    CONFLICT_PROFILE_LIMITS: {
        "severity": SEVERITY_CONFLICT,
        "title": "Risikoprofil limitiert das Ziel",
        "body_advisor": (
            "Das gewünschte Ziel «{goal_label}» ist mit dem aktuellen Risikoprofil "
            "«{profile_label}» nicht plausibel erreichbar (Wahrscheinlichkeit {prob}). Eine höhere "
            "Zielrendite würde ein höheres Risikobudget erfordern. Optionen: Ziel "
            "anpassen, Horizont verlängern, Sparrate erhöhen — oder im Rahmen einer "
            "neuen FINMA-Eignungsprüfung die Risikofähigkeit neu erheben."
        ),
        "body_client": (
            "Mit Ihrem heutigen Anlageprofil ist «{goal_label}» schwer erreichbar. "
            "Bevor wir mehr Risiko nehmen, sollten wir prüfen, ob das Ziel oder der "
            "Zeithorizont angepasst werden kann. Eine andere Risikoeinstufung ist nur "
            "nach einer neuen Eignungsprüfung möglich."
        ),
        "actions": (
            "adjust_goal",
            "extend_horizon",
            "increase_savings",
            "review_riskprofile_with_assessment",
        ),
    },
    CONFLICT_GOAL_INCOMPATIBLE: {
        "severity": SEVERITY_CONFLICT,
        "title": "Ziele stehen im Konflikt",
        "body_advisor": (
            "Die Ziele «{goal_a}» und «{goal_b}» schliessen sich mit dem aktuellen "
            "Vermögen und Horizont mathematisch teilweise aus. Eine Priorisierung "
            "(Hardness) oder eine Anpassung eines der beiden Ziele ist nötig."
        ),
        "body_client": (
            "Sie haben zwei Ziele, die sich teilweise widersprechen. Wir sollten "
            "gemeinsam priorisieren, was Ihnen wichtiger ist."
        ),
        "actions": ("prioritize_goals", "adjust_goal"),
    },
    CONFLICT_SHARED_BOTTLENECK: {
        "severity": SEVERITY_CONFLICT,
        "title": "Gemeinsamer Engpass",
        "body_advisor": (
            "Die Ziele {goal_list} scheitern am selben Engpass ({event_label}). "
            "Es handelt sich um EINEN Konflikt, nicht um mehrere unabhängige: "
            "Wird der Engpass behoben (Zielbetrag, Zeitpunkt, Sparrate oder "
            "Priorität), verbessern sich alle betroffenen Ziele gemeinsam."
        ),
        "body_client": (
            "Mehrere Ihrer Ziele hängen am selben finanziellen Engpass. Wenn wir "
            "diesen einen Punkt gemeinsam lösen, profitieren alle betroffenen Ziele."
        ),
        "actions": ("prioritize_goals", "adjust_goal", "increase_savings"),
    },
    CONFLICT_DATA_INSUFFICIENT: {
        "severity": SEVERITY_CONFLICT,
        "title": "Datenbasis reicht für das Ziel nicht aus",
        "body_advisor": (
            "Aus heutigem Vermögen, geplanten Zuflüssen und Anlagehorizont ist "
            "«{goal_label}» mathematisch nicht zu decken — unabhängig vom Risikoprofil. "
            "Bitte Eingaben prüfen: Anlagebetrag, Cashflows, Zielbetrag, Zeithorizont."
        ),
        "body_client": (
            "Mit dem heutigen Anlagebetrag und Ihren geplanten Einzahlungen erreichen "
            "wir «{goal_label}» auch bei höchstem Risikoprofil nicht. Wir müssten "
            "gemeinsam einen Hebel ansetzen — etwa Zielbetrag, Sparrate oder "
            "Zeitrahmen."
        ),
        "actions": ("increase_savings", "extend_horizon", "adjust_goal"),
    },
    CONFLICT_RESERVE_EXCEEDS_WEALTH: {
        "severity": SEVERITY_CONFLICT,
        "title": "Liquiditätsreserve übersteigt das Beratungsvermögen",
        "body_advisor": (
            "Die erforderliche Liquiditätsreserve ({reserve}) ist höher als "
            "das Beratungsvermögen ({wealth}). Es bleibt keine investierbare "
            "Strategiebasis: alle Soll-Beträge sind 0, und die Ziele lassen sich "
            "deshalb nicht aus dem Anlagevermögen decken. Ursache ist die Reserve, "
            "nicht ein einzelnes Ziel. Bitte Mindestreserve und Zielreserve in den "
            "Strategie-Vorgaben, den kurzfristigen Liquiditätsbedarf sowie das "
            "erfasste Beratungsvermögen prüfen."
        ),
        "body_client": (
            "Die vorgesehene Liquiditätsreserve ist höher als das Vermögen, das wir "
            "für Sie anlegen. Es bleibt deshalb kein Betrag zum Anlegen. Wir sollten "
            "gemeinsam die Höhe der Reserve prüfen."
        ),
        "actions": ("review_constraints",),
    },
    CONFLICT_RESERVE_BINDS_ALL_WEALTH: {
        "severity": SEVERITY_CONFLICT,
        "title": "Liquiditätsreserve bindet das gesamte Beratungsvermögen",
        "body_advisor": (
            "Die erforderliche Liquiditätsreserve ({reserve}) entspricht dem "
            "Beratungsvermögen ({wealth}) und bindet es vollständig. Es bleibt keine "
            "investierbare Strategiebasis: alle Soll-Beträge sind 0, und die Ziele "
            "lassen sich deshalb nicht aus dem Anlagevermögen decken. Ursache ist die "
            "Reserve, nicht ein einzelnes Ziel. Bitte Mindestreserve und Zielreserve "
            "in den Strategie-Vorgaben, den kurzfristigen Liquiditätsbedarf sowie das "
            "erfasste Beratungsvermögen prüfen."
        ),
        "body_client": (
            "Die vorgesehene Liquiditätsreserve bindet das gesamte Vermögen, das wir "
            "für Sie anlegen. Es bleibt deshalb kein Betrag zum Anlegen. Wir sollten "
            "gemeinsam die Höhe der Reserve prüfen."
        ),
        "actions": ("review_constraints",),
    },
    WARN_FALLBACK: {
        "severity": SEVERITY_WARNING,
        "title": "Allokation auf Bandbreiten-Mitte zurückgesetzt",
        "body_advisor": (
            # Sicherheits-Fix (2026-08-03): dieser Text feuerte bisher IMMER,
            # wenn der Risikobudget-Fallback greift -- auch im normalen
            # House-Matrix-Modus (Default), in dem gar kein stochastischer
            # Optimierer laeuft. Die vorherige Formulierung beschrieb damit
            # in der Mehrheit der Faelle den falschen Mechanismus.
            "Die berechnete Ziel-Allokation ueberschritt das Risikobudget Ihres "
            "Risikoprofils. Die Strategie verwendet stattdessen den Bandbreiten-Mittelwert "
            "des Risikoprofils als Basis (manuell gesetzte Mindest-/Maximalgrenzen bleiben "
            "dabei in Kraft). Bitte Ziele, Bandbreiten und Liquiditätsreserve prüfen."
        ),
        "body_client": (
            "Wir verwenden für Sie die bewährte Standardallokation Ihres Risikoprofils. "
            "Wenn Sie spezifische Zielvorgaben präzisieren, können wir die Allokation "
            "noch enger auf Sie zuschneiden."
        ),
        "actions": ("adjust_goal", "review_constraints"),
    },
    WARN_OVERRIDE: {
        "severity": SEVERITY_WARNING,
        "title": "Risikoprofil manuell übersteuert",
        "body_advisor": (
            "Das aus der Eignungsprüfung abgeleitete Risikoprofil wurde manuell auf "
            "«{override_label}» übersteuert (Begründung: «{reason}»). Die Allokation "
            "nutzt das übersteuerte Profil; die ursprüngliche Eignungsprüfung bleibt "
            "dokumentiert."
        ),
        "body_client": (
            "Wir haben gemeinsam mit Ihnen ein angepasstes Anlageprofil dokumentiert. "
            "Die ursprüngliche Einschätzung bleibt im Beratungsdossier erhalten."
        ),
        "actions": (),
    },
    # BAND-OVERRIDE-DISCLOSURE-001 (Audit 2026-10-14, F-BAND-1): eine
    # Mandatsbandbreite darf die Hausmatrix-Bandbreite des Risikoprofils
    # verlassen -- aber nie still. Die Hausmatrix ist der Eignungsrahmen.
    WARN_BAND_OUTSIDE_HOUSE_MATRIX: {
        "severity": SEVERITY_WARNING,
        "title": "Mandatsbandbreite ausserhalb der Hausmatrix",
        "body_advisor": (
            "{bucket_label}: Die Mandatsbandbreite {mandate_min} % bis {mandate_max} % "
            "liegt ausserhalb der Hausmatrix-Bandbreite {house_min} % bis {house_max} % "
            "des Risikoprofils «{profile_label}» (Score {score_bucket}). Die Allokation "
            "kann damit den Eignungsrahmen des Risikoprofils verlassen. Abweichung im "
            "Beratungsgespräch begründen und im Bandbreiten-Editor dokumentieren — "
            "ohne dokumentierte Begründung ist die Freigabe blockiert."
        ),
        "body_client": (
            "Für {bucket_label} wurde mit Ihnen eine Bandbreite vereinbart, die vom "
            "Standardrahmen Ihres Anlageprofils abweicht."
        ),
        "actions": ("review_constraints",),
    },
    # BAND-OVERRIDE-DISCLOSURE-001 (F-BAND-2): globale Modell-Obergrenze
    # (services/optimizer/constraints.py) kuerzt eine hoehere Vorgabe.
    WARN_GLOBAL_CAP_CLAMP: {
        "severity": SEVERITY_WARNING,
        "title": "Globale Obergrenze angewendet",
        "body_advisor": (
            "{bucket_label}: Die vorgegebene Obergrenze von {requested_max} % übersteigt "
            "die globale Modell-Obergrenze von {cap} %. Das stochastische Modell rechnet "
            "mit höchstens {cap} %; eine höhere Zielquote wird nicht umgesetzt."
        ),
        "body_client": (
            "Für {bucket_label} gilt eine allgemeine Obergrenze von {cap} %, die auch in "
            "Ihrer Strategie eingehalten wird."
        ),
        "actions": ("review_constraints",),
    },
    # AUDIT-2026-11 A1: ein Berater-Ziel wird nie still verworfen. Weicht
    # die umgesetzte Quote vom expliziten Ziel ab, wird das hier offengelegt.
    WARN_TARGET_ADJUSTED: {
        "severity": SEVERITY_WARNING,
        "title": "Berater-Zielquote angepasst",
        "body_advisor": (
            "{bucket_label}: Das vorgegebene Ziel von {requested} % ist mit den "
            "wirksamen Grenzen ({effective_min} % bis {effective_max} %) und den "
            "übrigen Vorgaben nicht vereinbar. Umgesetzt werden {effective} %."
        ),
        "body_client": (
            "Für {bucket_label} wird eine Quote von {effective} % umgesetzt, die "
            "innerhalb der für Ihre Strategie geltenden Grenzen liegt."
        ),
        "actions": ("review_constraints",),
    },
    WARN_LIQUIDITY_BAND_SYSTEM_EXTENDED: {
        "severity": SEVERITY_WARNING,
        "title": "Liquiditätsband systembedingt erweitert",
        "body_advisor": (
            "Liquidität: Das Band wurde systembedingt auf {extended} % erweitert "
            "({source}; Hausmatrix-Maximum {house_max} %). Das ist kein Austritt aus "
            "dem Eignungsrahmen und braucht keine Begründung."
        ),
        "body_client": (
            "Für Ihre Strategie wird eine Liquidität von {extended} % gehalten, "
            "{client_reason}."
        ),
        "actions": (),
    },
    INFO_LIQUIDITY_BAND_SYSTEM_EXTENDED: {
        "severity": SEVERITY_INFO,
        "title": "Liquiditätsband systembedingt erweitert",
        "body_advisor": (
            "Liquidität: Das Band wurde systembedingt auf {extended} % erweitert "
            "({source}; Hausmatrix-Maximum {house_max} %). Die Erweiterung liegt unter "
            "der Wesentlichkeitsschwelle; kein Austritt aus dem Eignungsrahmen, keine "
            "Begründung nötig."
        ),
        "body_client": (
            "Für Ihre Strategie wird eine Liquidität von {extended} % gehalten, "
            "{client_reason}."
        ),
        "actions": (),
    },
    CONFLICT_BAND_REASON_MISSING: {
        "severity": SEVERITY_CONFLICT,
        "title": "Begründung für Abweichung vom Eignungsrahmen fehlt",
        "body_advisor": (
            "{bucket_labels}: Die Mandatsbandbreite verlässt den Eignungsrahmen des "
            "Risikoprofils «{profile_label}» (Score {score_bucket}). Ohne dokumentierte "
            "Begründung ist die Freigabe der Empfehlung blockiert. Bitte im "
            "Bandbreiten-Editor eine Begründung erfassen und die Strategie neu berechnen."
        ),
        "body_client": (
            "Die vereinbarte Bandbreite weicht vom Standardrahmen Ihres Anlageprofils ab. "
            "Die Begründung wird im Beratungsgespräch dokumentiert, bevor die Empfehlung "
            "freigegeben wird."
        ),
        "actions": ("review_constraints",),
    },
    WARN_TARGET_FALLBACK_RESET: {
        "severity": SEVERITY_WARNING,
        "title": "Berater-Zielquote durch Risikobudget-Fallback ersetzt",
        "body_advisor": (
            "{bucket_label}: Das Berater-Ziel von {requested} % wird nicht umgesetzt. "
            "Die Allokation überschritt das Risikobudget des Risikoprofils "
            "({risk_budget} % Risky Fraction); sie wurde deshalb auf die "
            "Bandbreiten-Mitte zurückgesetzt. Umgesetzt werden {effective} %. "
            "Ihre Mindest- und Maximalgrenzen bleiben in Kraft."
        ),
        "body_client": (
            "Für {bucket_label} wird eine Quote von {effective} % umgesetzt, damit "
            "Ihre Strategie innerhalb des Risikorahmens Ihres Anlageprofils bleibt."
        ),
        "actions": ("review_constraints",),
    },
}


# --------------------------------------------------------------------------
# Sprachlich verbotene Phrasen (gegen FINMA-/Beratungs-Ethik-Brüche)
# --------------------------------------------------------------------------

# Diese Substrings DÜRFEN in keinem MESSAGE_TEMPLATES-body vorkommen.
# Test deckt das ab. Bei Ergänzungen neuer Templates immer mitprüfen.
_FORBIDDEN_SUBSTRINGS: tuple[str, ...] = (
    "Erhöhen Sie Ihr Risiko",
    "Erhöhen Sie das Risiko",
    "raise your risk",
    "garantiert",
    "Garantie",
    "ist sicher",
    "wird erreicht",
    "perfekt",
    "Top-Strategie",
    "Optimal für Sie",  # "Optimal" als Marketing-Superlativ; "optimiert" ist erlaubt
)


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------


def format_message(code: str, **kwargs: Any) -> dict[str, Any]:
    """Liefert eine fertig formatierte Message für den gegebenen Code.

    Args:
        code: einer aus ALL_CODES.
        **kwargs: Placeholder-Werte (z.B. goal_label, prob, profile_label,
            override_label, reason, goal_a, goal_b). Fehlende Placeholder
            bleiben als {name} im Text stehen (defensiv, keine Exception).

    Returns:
        {"code", "severity", "title", "body_advisor", "body_client", "actions",
         "goal_id"} — actions als list[str]; goal_id ist None, wenn nicht
         als kwarg übergeben.

    Raises:
        ValueError: bei unbekanntem code (defensives Fail-Fast — Tippfehler
            in Codex' classify_messages soll sofort knallen, nicht silent).
    """
    template = MESSAGE_TEMPLATES.get(code)
    if template is None:
        raise ValueError(
            f"Unbekannter Message-Code {code!r}. "
            f"Erwartet einer aus: {', '.join(ALL_CODES)}"
        )
    return {
        "code": code,
        "severity": template["severity"],
        "title": _safe_format(template["title"], kwargs),
        "body_advisor": _safe_format(template["body_advisor"], kwargs),
        "body_client": _safe_format(template["body_client"], kwargs),
        "actions": list(template["actions"]),
        "goal_id": kwargs.get("goal_id"),
    }


def classify_messages(
    allocation: Any,
    achievability: list[dict] | tuple[dict, ...] | None,
    optimization_status: str | None,
    mandate: Any,
    assessment: Any,
) -> list[dict[str, Any]]:
    """Klassifiziert Allocation-/Goal-Zustand in advisor-facing Messages.

    Die Funktion ist deterministisch und nutzt nur persistierbare Inputs:
    TargetAllocation-Felder, Achievability-Liste und RiskAssessment-Override.
    Dadurch kann /current/payload ohne neuen Solver-Lauf dieselben Messages
    rekonstruieren.
    """
    messages: list[dict[str, Any]] = []
    # H285-02: Reserve >= Beratungsvermoegen -> Strategiebasis 0 (B7: darueber
    # und Gleichstand mit je eigenem Code und Wortlaut). Diese Meldung
    # steht vor allen Zielmeldungen (das Banner zeigt den ersten Konflikt).
    reserve_message = _reserve_exceeds_wealth_message(allocation, mandate)
    if reserve_message is not None:
        messages.append(reserve_message)
    status = str(optimization_status or _get(allocation, "optimization_status") or "")
    limiting_factor = str(_get(allocation, "limiting_factor") or "")
    if status == "fallback_house_matrix":
        messages.append(format_message(WARN_FALLBACK))

    if int(_get(assessment, "is_overridden", 0) or 0) == 1 and _get(assessment, "override_score_x10") is not None:
        override_message = format_message(
            WARN_OVERRIDE,
            override_label=_get(assessment, "override_profile") or _get(assessment, "final_profile") or "Override",
            reason=_get(assessment, "override_reason") or "dokumentiert",
        )
        # RISK-OVERRIDE-WRITE-BOUNDARY-001 Restbefund B: die Meldung nennt die
        # wirksame RiskOverrideDecisionV1 (ID + Hash), damit Strategie-
        # Begruendung und Decision-Log eindeutig verknuepft sind.
        from services.risk_override_decision import decision_reference

        decision_id = _get(assessment, "override_decision_id")
        decision_hash = _get(assessment, "override_decision_hash")
        override_message["override_decision_id"] = decision_id
        override_message["override_decision_hash"] = decision_hash
        # RISK-OVERRIDE-LEGACY-REMEDIATION-001: Altbestand blockiert die
        # Strategie bewusst NICHT, die Meldung verlangt aber die Bestaetigung
        # (Risikoprofil-Ansicht -> "Override bestaetigen").
        override_message["legacy_remediation_required"] = not decision_id
        override_message["body_advisor"] += (
            f" Override-Entscheid: {decision_reference(decision_id, decision_hash)}."
            if decision_id
            else " Override aus Altbestand (ohne Decision-Nachweis vor RiskOverrideDecisionV1)"
            " -- bitte bestaetigen: Risikoprofil-Ansicht, Aktion \"Override bestaetigen\"."
            " Bis dahin ist keine Signatur des Risikoprofils moeglich."
        )
        # RISK-PROFILE-SIGNOFF-001: Signoff-Zustand des uebersteuerten Profils
        # -- nach jedem Override ist eine neue Signatur Pflicht, bis ein an
        # genau diese Decision gebundener RiskProfileSignoffV1 vorliegt.
        from services.risk_profile_signoff import (
            STATE_INTEGRITY_MISMATCH,
            STATUS_SIGNED,
            signoff_reference,
            verified_signoff_state,
        )

        # Codex-Closure-Review PR #662: derselbe Binding-Verifier wie API/PDF
        # -- ein nicht mehr passender Signoff wird nie als gueltig gemeldet.
        state = verified_signoff_state(None, assessment)
        signoff_id = _get(assessment, "signoff_id") if state == STATUS_SIGNED else None
        signoff_hash = _get(assessment, "signoff_hash") if state == STATUS_SIGNED else None
        override_message["signoff_state"] = state
        override_message["signoff_id"] = signoff_id
        override_message["signoff_hash"] = signoff_hash
        if state == STATE_INTEGRITY_MISMATCH:
            override_message["body_advisor"] += (
                " Signatur-Nachweis passt nicht zum aktuellen Risikoprofil -- "
                "neue Signatur des Risikoprofils erforderlich."
            )
        elif decision_id or state == STATUS_SIGNED:
            override_message["body_advisor"] += (
                f" Signoff: {signoff_reference(signoff_id, signoff_hash)}."
                if state == STATUS_SIGNED
                else " Neue Signatur des Risikoprofils erforderlich (aktueller Override ist nicht signiert)."
            )
        messages.append(override_message)

    # GOAL-ACHIEVABILITY-ATTRIBUTION-001: die Plan-Solvenz-Zeile
    # (evaluation_scope=joint_plan) ist kein Ziel und erzeugt keine
    # Zielmeldung.
    priority_rows = [
        row for row in (list(achievability or []))
        if str(row.get("evaluation_scope") or "") != "joint_plan"
        and _hardness_key(row.get("hardness")) in ("hart", "primaer")
    ]
    if not priority_rows:
        return _dedupe_messages(messages)

    not_reachable = [
        row for row in priority_rows
        if str(row.get("status") or "") == "nicht_erreichbar"
    ]
    if reserve_message is not None and not_reachable:
        # H285-02: ohne Strategiebasis sind die Ziele wegen der Reserve nicht
        # erreichbar. Eine Zielmeldung ("Zielbetrag, Sparrate, Zeitrahmen")
        # wuerde die falsche Ursache nennen.
        return _dedupe_messages(messages)
    tight_rows = [
        row for row in priority_rows
        if str(row.get("status") or "") == "knapp"
    ]

    shared_event = _single_shared_failure_event(not_reachable)
    if len(not_reachable) >= 2 and shared_event is not None:
        # GOAL-ACHIEVABILITY-ATTRIBUTION-001: alle nicht erreichbaren
        # bindenden Ziele tragen dieselbe typisierte Ursache -> genau EINE
        # Konfliktmeldung, die alle betroffenen Ziele nennt.
        worst = _sort_by_probability(not_reachable)
        messages.append(format_message(
            CONFLICT_SHARED_BOTTLENECK,
            goal_list=", ".join(f"«{_goal_label(row)}»" for row in worst),
            event_label=_failure_event_label(shared_event),
            goal_id=worst[0].get("goal_id"),
        ))
    elif len(not_reachable) >= 2:
        worst = _sort_by_probability(not_reachable)
        messages.append(format_message(
            CONFLICT_GOAL_INCOMPATIBLE,
            goal_a=_goal_label(worst[0]),
            goal_b=_goal_label(worst[1]),
            goal_id=worst[0].get("goal_id"),
        ))
    elif not_reachable:
        row = _sort_by_probability(not_reachable)[0]
        if _is_profile_limited(allocation, limiting_factor):
            messages.append(format_message(
                CONFLICT_PROFILE_LIMITS,
                goal_label=_goal_label(row),
                profile_label=_profile_label(assessment),
                prob=_prob_pct(row),
                goal_id=row.get("goal_id"),
            ))
        else:
            messages.append(format_message(
                CONFLICT_DATA_INSUFFICIENT,
                goal_label=_goal_label(row),
                goal_id=row.get("goal_id"),
            ))
    elif tight_rows:
        row = _sort_by_probability(tight_rows)[0]
        messages.append(format_message(
            OK_TIGHT,
            goal_label=_goal_label(row),
            prob=_prob_pct(row),
            goal_id=row.get("goal_id"),
        ))
    else:
        messages.append(format_message(OK_COMFORTABLE))

    return _dedupe_messages(messages)


def _reserve_exceeds_wealth_message(allocation: Any, mandate: Any) -> dict[str, Any] | None:
    """H285-02: Konfliktmeldung, wenn die Reserve die Strategiebasis auf 0 setzt.

    Liest nur persistierte Werte der Allokation (``*_at_generation_rappen``):
    Strategiebasis = Beratungsvermoegen - Reserve ausserhalb der Allokation.
    Fehlt einer der Werte (Altbestand, Schattenlauf), gibt es keine Meldung.

    B7 (Codex H-285/H-287): "uebersteigt"/"hoeher als" gilt nur, wenn die
    ausgewiesene Reserve strikt ueber dem Beratungsvermoegen liegt. Bei
    Gleichstand ist die Basis ebenfalls 0, aber die Reserve "bindet das
    gesamte Beratungsvermoegen" (eigener Code). Titel, Beratertext und
    Kundentext vergleichen damit denselben Betrag, der auch angezeigt wird.
    Eine fehlende Mandatswaehrung (Altdaten) wird nicht als CHF erfunden --
    die Betraege stehen dann ohne Waehrungskuerzel.
    """
    wealth = _int_or_none(_get(allocation, "advisory_wealth_at_generation_rappen"))
    external = _int_or_none(_get(allocation, "external_reserve_at_generation_rappen"))
    if wealth is None or external is None or wealth <= 0 or external < wealth:
        return None
    needed = _int_or_none(_get(allocation, "reserve_needed_at_generation_rappen"))
    currency = str(_get(mandate, "base_currency") or "").strip().upper()
    shown_reserve = max(external, needed or 0)
    code = (
        CONFLICT_RESERVE_EXCEEDS_WEALTH if shown_reserve > wealth
        else CONFLICT_RESERVE_BINDS_ALL_WEALTH
    )
    return format_message(
        code,
        reserve=_format_amount(shown_reserve, currency),
        wealth=_format_amount(wealth, currency),
    )


def _int_or_none(value: Any) -> int | None:
    try:
        return None if value is None else int(value)
    except (TypeError, ValueError):
        return None


def _format_amount(rappen: int, currency: str) -> str:
    """Ganzer Betrag mit Tausender-Apostroph, z.B. ``CHF 1'097'000``.

    B7: ohne Waehrung (Altdaten) nur die Zahl -- kein erfundenes Kuerzel.
    """
    whole = (2 * abs(int(rappen)) + 100) // 200
    return (f"{currency} " if currency else "") + f"{whole:,}".replace(",", "'")


def _single_shared_failure_event(rows: list[dict]) -> str | None:
    """Gemeinsame typisierte Ursache ALLER Zeilen, sonst None.

    GOAL-FAILURE-EVENT-MODE-COLLAPSE-001 (Engine v10): nur ein Ereignis, das
    die GESAMTE Fehlschlagsmasse jeder Zeile traegt
    (``goal_attribution.shared_failure_event``). Teilmasse anderer Ursachen
    oder Zeilen ohne Ursache -- etwa Altbewertungen -- gelten konservativ
    als je eigene Ursache.
    """
    from services.optimizer.goal_attribution import shared_failure_event

    return shared_failure_event(rows)


def _failure_event_label(event_id: str) -> str:
    prefix = "liquiditaetsengpass-jahr-"
    if event_id.startswith(prefix):
        return f"Liquiditätsengpass im Planjahr {event_id[len(prefix):]}"
    return "gemeinsame Zielschwelle"


def _get(obj: Any, name: str, default: Any = None) -> Any:
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(name, default)
    return getattr(obj, name, default)


def _hardness_key(value: Any) -> str:
    raw = str(value or "").strip().lower()
    if raw in ("hart", "hard"):
        return "hart"
    if raw in ("primaer", "primär", "primary"):
        return "primaer"
    if raw in ("opportunistisch", "opportunistic", "opp"):
        return "opportunistisch"
    return raw


def _goal_label(row: dict[str, Any]) -> str:
    return str(row.get("label") or row.get("goal_label") or row.get("goal_id") or "Ziel")


def _prob_pct(row: dict[str, Any]) -> str:
    """H-365 N-c3: derselbe Text wie die Zieltabelle (eine Regel: exakte bps,
    half-up, «> 99 %»/«< 1 %», Schweizer Typografie «72 %»). Vorher Banker's
    Rounding «ca. 72%» neben «73 %» in der Tabelle."""
    try:
        probability = float(row.get("probability") or 0.0)
    except (TypeError, ValueError):
        probability = 0.0
    return format_bps_as_probability(probability_bps(max(0.0, min(1.0, probability))))


def _sort_by_probability(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: float(row.get("probability") or 0.0))


def _profile_label(assessment: Any) -> str:
    if int(_get(assessment, "is_overridden", 0) or 0) == 1:
        return str(_get(assessment, "override_profile") or _get(assessment, "final_profile") or "dokumentiertes Profil")
    return str(_get(assessment, "final_profile") or "dokumentiertes Profil")


def _is_profile_limited(allocation: Any, limiting_factor: str) -> bool:
    if limiting_factor == "risikoprofil":
        return True
    risky = _get(allocation, "risky_fraction_bps_at_generation", None)
    if risky is None:
        risky = _get(allocation, "risky_fraction_bps", None)
    budget = _get(allocation, "risk_budget_bps_at_generation", None)
    if risky is None or budget is None:
        return False
    try:
        return int(risky) >= int(budget) - 50
    except (TypeError, ValueError):
        return False


def _dedupe_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str | None]] = set()
    out: list[dict[str, Any]] = []
    for msg in messages:
        key = (str(msg.get("code") or ""), msg.get("goal_id"))
        if key in seen:
            continue
        seen.add(key)
        out.append(msg)
    return out


def _safe_format(text: str, kwargs: dict[str, Any]) -> str:
    """str.format mit defensivem Fallback: fehlende Placeholder bleiben
    als {name} im Text stehen, statt eine KeyError-Exception zu werfen.

    Begründung: bei verschachtelten Aufrufen aus Codex' classify_messages
    soll ein vergessener Placeholder im UI sichtbar werden (Debug-Hilfe),
    nicht das gesamte Backend-Response zerstören.
    """
    class _SilentDict(dict):
        def __missing__(self, key):
            return "{" + key + "}"

    return text.format_map(_SilentDict(kwargs))
