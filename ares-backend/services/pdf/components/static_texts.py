"""Statische Kundentexte der Anlagestrategie- und Backtest-PDFs (Methodik,
Bestaetigung, Glossar, rechtliche Hinweise, Deckblatt).

PK-01 (H-323 M2, 26.12.2026): alle Texte sind eigenstaendig fuer Ares
geschrieben und beschreiben nur, was Ares tatsaechlich rechnet und einsetzt
(Hausstrategie + Pruefstichprobe, freigegebenes Produktuniversum,
Bandbreiten). Der Waechtertest tests/test_pk01_own_customer_texts.py prueft
jeden Kundentext gegen gehashte 7-Wort-Folgen einer Referenzvorlage. Keine
Marken-Eigennamen Dritter. Rechtlich noetige Inhalte (Fondsunterlagen,
US-Personen, Risiken, keine Garantie) bleiben inhaltlich erhalten; den
Wortlaut prueft vor dem Launch Recht/Compliance (Dok. 104).
"""
from __future__ import annotations


# G7 N-894-15: Referenzwaehrung = Mandatswaehrung, ausgeschrieben im Nominativ.
# Unbekannte Codes erscheinen ehrlich als Code (keine geratene Bezeichnung).
REFERENCE_CURRENCY_NOMINATIVE_DE: dict[str, str] = {
    "CHF": "der Schweizer Franken",
    "EUR": "der Euro",
    "USD": "der US-Dollar",
    "GBP": "das britische Pfund",
    "JPY": "der japanische Yen",
}


def reference_currency_phrase(currency: str | None) -> str:
    code = str(currency or "").upper().strip()
    if not code:
        return "die Mandatswährung"
    return REFERENCE_CURRENCY_NOMINATIVE_DE.get(code, code)


def with_reference_currency(text: str, currency: str | None) -> str:
    return text.replace("{referenzwaehrung}", reference_currency_phrase(currency))


INVESTITIONSANSATZ_TITLE = "Investitionsansatz"
# PK-01 / H-327: Aufbau Ziel -> Herleitung -> Strategietreue -> Ueberpruefung.
# Jeder Satz muss fuer jeden Fall wahr sein, in dem er gedruckt wird: die
# Herleitung folgt dem gespeicherten Entscheid der Allokation
# (optimization_disclosure_state), die Kostenaussage derselben Kostenbasis wie
# der Glossar (cost_basis_status, H-310c).
_INVESTITIONSANSATZ_ZIEL = (
    "Ihre Anlagestrategie richtet sich nach Ihren Zielen. Wir legen mit "
    "Ihnen fest, wie Ihr Vermögen langfristig auf Liquidität, "
    "Obligationen, Aktien, Immobilien und alternative Anlagen aufgeteilt "
    "wird (strategische Allokation). Diese Aufteilung steht im Teil "
    "«Ihre persönliche Anlagestrategie». Referenzwährung ist "
    "{referenzwaehrung}; Beträge und Renditen sind in dieser Währung "
    "gerechnet."
)
_INVESTITIONSANSATZ_HERLEITUNG = (
    "So entsteht die Empfehlung: Ausgangspunkt ist die Hausstrategie für "
    "Ihr Risikoprofil, angepasst an Ihre Präferenzen und Vorgaben. Eine "
    "Simulation vieler möglicher Marktverläufe zeigt, wie gut die Strategie "
    "Ihre Ziele erreicht, unter Berücksichtigung Ihres Vermögens und Ihrer "
    "geplanten Ein- und Auszahlungen."
)
# Kostenbasis der Simulation: dieselbe Regel wie kennzahlen_definitions
# (netto nur bei FORECAST_COST_NET, sonst brutto).
_INVESTITIONSANSATZ_KOSTEN_NET = (
    "Die vereinbarten Mandatsgebühren sind dabei abgezogen, die Produktkosten "
    "(TER) nicht."
)
_INVESTITIONSANSATZ_KOSTEN_GROSS = (
    "Mandatsgebühren und Produktkosten (TER) sind dabei nicht abgezogen."
)

# Herleitung je gespeichertem Entscheid (services/optimizer/solver.py
# _significance_vs_house_anchor, services/optimizer/house_prior.py).
OPTIMIZATION_HOUSE_ONLY = "house_only"            # Hausmatrix, nicht optimiert
OPTIMIZATION_MANUAL = "manual"                    # Quoten vom Berater gesetzt
OPTIMIZATION_HOUSE_PRIOR = "house_prior"          # Hausmatrix als Anker, Holdout: nicht schlechter
OPTIMIZATION_HOUSE_PRIOR_UNTESTED = "house_prior_untested"  # Anker, Holdout-Pruefung aus
OPTIMIZATION_NO_DEVIATION = "no_deviation"        # Optimierung = Hausstrategie
OPTIMIZATION_HOUSE_KEPT = "house_kept"            # Abweichung nicht bestaetigt
OPTIMIZATION_SIGNIFICANT = "optimizer_significant"  # Ziele gesichert besser
OPTIMIZATION_RISK_VARIANT = "optimizer_risk_measure"  # Risikomass gesichert besser
OPTIMIZATION_UNTESTED = "optimizer_untested"      # kein Vergleich moeglich
OPTIMIZATION_UNKNOWN = "unknown"                  # nicht belegt -> kein Satz

_OPTIMIZATION_TEXTS = {
    OPTIMIZATION_HOUSE_ONLY: (
        "Die empfohlene Aufteilung ist die so angepasste Hausstrategie; sie "
        "wurde nicht zusätzlich optimiert."
    ),
    OPTIMIZATION_MANUAL: (
        "Die Gewichte der Anlageklassen hat Ihre Beraterin bzw. Ihr Berater "
        "begründet festgelegt; geprüft ist, dass sie im Risikobudget Ihres "
        "Profils liegen."
    ),
    OPTIMIZATION_HOUSE_PRIOR: (
        "Die Aufteilung wurde zusätzlich optimiert, mit der Hausstrategie als "
        "Anker: Von ihr wird nur so weit abgewichen, wie es die Zielerreichung "
        "in der Simulation verbessert. Auf einer separaten Prüfstichprobe von "
        "Marktverläufen, die für die Optimierung nicht verwendet wurde, "
        "erreicht das Ergebnis Ihre Ziele nicht statistisch gesichert "
        "schlechter als die Hausstrategie."
    ),
    OPTIMIZATION_HOUSE_PRIOR_UNTESTED: (
        "Die Aufteilung wurde zusätzlich optimiert, mit der Hausstrategie als "
        "Anker: Von ihr wird nur so weit abgewichen, wie es die Zielerreichung "
        "in der Simulation verbessert. Eine Prüfung auf einer separaten "
        "Stichprobe von Marktverläufen fand für diese Strategie nicht statt."
    ),
    OPTIMIZATION_NO_DEVIATION: (
        "Eine zusätzliche Optimierung ergab keine Abweichung; massgebend ist "
        "die Hausstrategie."
    ),
    OPTIMIZATION_HOUSE_KEPT: (
        "Eine optimierte Abweichung wurde nicht übernommen, weil sie sich auf "
        "einer separaten Prüfstichprobe von Marktverläufen nicht als besser "
        "bestätigen liess; massgebend ist die Hausstrategie."
    ),
    OPTIMIZATION_SIGNIFICANT: (
        "Die Aufteilung weicht von der Hausstrategie ab, weil sie Ihre Ziele "
        "auf einer separaten Prüfstichprobe von Marktverläufen, die für die "
        "Suche nicht verwendet wurde, statistisch gesichert besser erreicht."
    ),
    OPTIMIZATION_RISK_VARIANT: (
        "Die Aufteilung weicht von der Hausstrategie ab, weil sie auf einer "
        "separaten Prüfstichprobe von Marktverläufen das gewählte Risikomass "
        "statistisch gesichert und deutlich verbessert, ohne dass Ihre Ziele "
        "statistisch gesichert schlechter erreicht werden."
    ),
    OPTIMIZATION_UNTESTED: (
        "Die Aufteilung wurde zusätzlich optimiert. Ob sie Ihre Ziele besser "
        "erreicht als die Hausstrategie, konnte nicht geprüft werden, weil "
        "für diesen Vergleich keine mit Ihren Vorgaben vereinbare "
        "Hausstrategie oder keine Prüfung zur Verfügung stand; massgebend ist "
        "die optimierte Aufteilung."
    ),
}

_INVESTITIONSANSATZ_STRATEGIETREUE = (
    "Wir bleiben bei der vereinbarten Strategie. Auf kurzfristige "
    "Marktbewegungen reagieren wir nicht; Markt-Timing, taktische "
    "Umschichtungen und Wetten auf Prognosen gehören nicht zu unserem "
    "Ansatz. Über lange Zeiträume bestimmt vor allem die Aufteilung auf "
    "die Anlageklassen, wie stark ein breit gestreutes Vermögen schwankt "
    "und was es abwirft. Häufige Umschichtungen kosten dagegen Geld und "
    "verbessern das Ergebnis selten."
)
# H-327 P1-3: die Bandbreitenpruefung laeuft nur auf Anstoss
# (routers/review.py system-refresh), nicht laufend (Anlagephilosophie).
_INVESTITIONSANSATZ_UEBERPRUEFUNG = (
    "Die Strategie gilt, solange sich Ihre Verhältnisse nicht wesentlich "
    "ändern. Wir überprüfen sie mit Ihnen bei der periodischen "
    "Aktualisierung der Eignungsprüfung und wenn Sie uns eine Veränderung "
    "melden, etwa einen Stellenwechsel, die Pensionierung, eine Erbschaft, "
    "neue Ziele oder einen anderen Anlagehorizont. Bei diesen "
    "Überprüfungsgesprächen vergleichen wir Ihr Depot mit den vereinbarten "
    "Bandbreiten; eine laufende Überwachung Ihres Depots findet nicht "
    "statt. Die Gewichte der Anlageklassen ändern wir nicht ohne Ihre "
    "Zustimmung."
)
_INVESTITIONSANSATZ_GARANTIE = (
    "Ob Ihre Ziele erreicht werden, hängt von der künftigen Entwicklung "
    "der Finanzmärkte ab, die niemand vorhersagen kann. Eine Garantie für "
    "das Erreichen der Ziele gibt es deshalb nicht."
)


def optimization_text(state: str | None) -> str | None:
    """Satz zur Herleitung je Entscheid; None = nicht belegt (kein Satz)."""
    return _OPTIMIZATION_TEXTS.get(str(state or ""))


def optimization_disclosure_state(effective_constraints: object) -> str:
    """Herleitung der gespeicherten Allokation (``effective_constraints_json``
    der TargetAllocation, als JSON-Text oder dict). Liest nur gespeicherte
    Entscheide; was nicht belegt ist, ergibt ``unknown`` (kein Satz)."""
    import json

    data = effective_constraints
    if isinstance(data, (str, bytes)):
        try:
            data = json.loads(data or "{}")
        except (TypeError, ValueError):
            return OPTIMIZATION_UNKNOWN
    if not isinstance(data, dict):
        return OPTIMIZATION_UNKNOWN
    method = str(data.get("active_method") or "")
    if method in ("house_matrix", "fallback_house_matrix"):
        return OPTIMIZATION_HOUSE_ONLY
    if method == "manual_override":
        return OPTIMIZATION_MANUAL
    basis = data.get("optimization_model_basis")
    resampling = basis.get("resampling") if isinstance(basis, dict) else None
    if method != "stochastic" or not isinstance(resampling, dict):
        return OPTIMIZATION_UNKNOWN
    decision = str(resampling.get("decision") or "")
    prior = resampling.get("house_prior")
    significance = resampling.get("significance")
    reason = ""
    if decision.startswith("house_prior") and isinstance(prior, dict):
        reason = str(prior.get("reason") or "")
    elif isinstance(significance, dict):
        reason = str(significance.get("reason") or "")
    if reason in ("identical_to_house_anchor", "within_solver_tolerance_of_house_anchor"):
        return OPTIMIZATION_NO_DEVIATION
    if decision == "house_prior":
        if reason == "not_significantly_worse_than_house":
            return OPTIMIZATION_HOUSE_PRIOR
        if reason == "disclosure_disabled":
            return OPTIMIZATION_HOUSE_PRIOR_UNTESTED
        return OPTIMIZATION_UNKNOWN
    if decision in ("house_prior_guard", "house_prior_fail_closed", "house_matrix"):
        return OPTIMIZATION_HOUSE_KEPT
    if decision == "optimizer" and isinstance(significance, dict):
        if significance.get("decision_level") == "risk_measure_only":
            return OPTIMIZATION_RISK_VARIANT
        return OPTIMIZATION_SIGNIFICANT
    if decision == "optimizer_untested":
        return OPTIMIZATION_UNTESTED
    return OPTIMIZATION_UNKNOWN


def investitionsansatz_paragraphs(
    currency: str | None = None,
    *,
    cost_basis_status: str | None = None,
    optimization_state: str | None = None,
) -> list[str]:
    """Investitionsansatz des Laufs (H-327): Kostenbasis wie im Glossar,
    Herleitung wie gespeichert; ohne Beleg kein Satz zur Optimierung."""
    net = cost_basis_status == "net_of_mandate_fees"
    herleitung = " ".join(
        part for part in (
            _INVESTITIONSANSATZ_HERLEITUNG,
            _INVESTITIONSANSATZ_KOSTEN_NET if net else _INVESTITIONSANSATZ_KOSTEN_GROSS,
            optimization_text(optimization_state),
        ) if part
    )
    return [
        with_reference_currency(_INVESTITIONSANSATZ_ZIEL, currency),
        herleitung,
        _INVESTITIONSANSATZ_STRATEGIETREUE,
        _INVESTITIONSANSATZ_UEBERPRUEFUNG,
        _INVESTITIONSANSATZ_GARANTIE,
    ]


# Neutrale Fassung (ohne Lauf: brutto, Herleitung nicht belegt).
INVESTITIONSANSATZ_TEXT = investitionsansatz_paragraphs(None)


ANLAGEUNIVERSUM_TITLE = "Anlageuniversum"
# PK-01: nur, was Ares einsetzen kann -- Produkttypen
# (services/portfolio_engine.py ALLOWED_PRODUCT_TYPES), Anlageklassen und die
# Filter der Praeferenzen (core/preference_labels.py: Fonds/ETF only,
# kotiert only, keine Derivate/Hebel/strukturierten Produkte, Waehrung);
# Eignungsregeln je Produkt (services/product_eligibility.py, fail-closed).
ANLAGEUNIVERSUM_INTRO = (
    "Für die Umsetzung kommen nur Produkte in Frage, die wir in unserem "
    "Produktuniversum geprüft und freigegeben haben. Jedes Produkt muss zu "
    "Ihrem Risikoprofil, zu Ihren Kenntnissen und Erfahrungen und zu Ihren "
    "Präferenzen passen; sonst setzen wir es nicht ein. Je nach "
    "Produktuniversum und Ihren Vorgaben sind das:"
)
ANLAGEUNIVERSUM_BULLETS = [
    "Liquidität: Kontoguthaben, Festgeld oder Geldmarktfonds;",
    "Obligationen, Aktien und Immobilien: vor allem kollektive Anlagen wie "
    "Anlagefonds, Indexfonds, ETF und Immobilienfonds, aktiv oder passiv "
    "verwaltet, daneben einzelne Aktien und Anleihen;",
    "alternative Anlagen wie Gold, liquide alternative Anlagen, Hedge-Fonds "
    "oder Private Equity, soweit Ihre Präferenzen sie zulassen;",
    "strukturierte Produkte, sofern Sie diese nicht ausgeschlossen haben.",
]
ANLAGEUNIVERSUM_OUTRO = [
    "Ein Fonds kann gemäss seinen Fondsunterlagen Derivate einsetzen, zum "
    "Beispiel zur Absicherung. Legt ein Fonds sein Vermögen in andere Fonds "
    "an (Dachfonds), fallen Kosten in der Regel auf beiden Ebenen an; die "
    "ausgewiesene TER schliesst sie ein, soweit der Fonds sie angibt.",
    "Mit Ihren Präferenzen können Sie die Auswahl weiter eingrenzen, etwa auf "
    "Fonds und ETF, auf kotierte Instrumente, auf Anlagen in der "
    "Referenzwährung oder ohne Derivate, Hebelprodukte und strukturierte "
    "Produkte. Ihre Vorgaben sind in diesem Dokument festgehalten.",
    "Referenzwährung ist {referenzwaehrung}. Anlagen in anderen Währungen "
    "sind möglich; ihr Wert schwankt dann auch mit dem Wechselkurs. Haben Sie "
    "eine Währungsabsicherung gewählt, werden dafür nach Möglichkeit "
    "währungsgesicherte Anteilsklassen eingesetzt.",
]


ZUSAMMENFASSUNG_TITLE = "Zusammenfassung"
# PK-01: der dritte Absatz folgt dem Mandatstyp -- im Beratungsmandat darf der
# Berater nichts ohne Auftrag aendern (wie disclaimer_paragraphs, H7 C-3).
_ZUSAMMENFASSUNG_BASIS = (
    "Dieses Dokument hält die strategische Allokation fest, die wir Ihnen "
    "empfehlen. Sie beruht auf Ihren Angaben zu Kenntnissen und Erfahrungen, "
    "auf Ihrem Risikoprofil aus der Eignungsprüfung, auf Ihrem Vermögen, "
    "Ihren geplanten Ein- und Auszahlungen und Ihren Zielen, auf Ihrer "
    "statistischen Lebenserwartung und auf Ihren Präferenzen."
)
# H-327 P1-4: wer umsetzt, folgt dem Mandatstyp (VV: wir; Beratung: Sie
# entscheiden, Umsetzung auf Auftrag; sonst keine Umsetzungsaussage).
_ZUSAMMENFASSUNG_ZIELWERTE = (
    "Mit Ihrer Bestätigung nehmen Sie zur Kenntnis: Die empfohlenen Gewichte "
    "sind Zielwerte. Bei einer Umsetzung lassen sie sich nicht auf die "
    "Nachkommastelle genau erreichen, zum Beispiel weil manche Fonds nur in "
    "ganzen Anteilen erhältlich sind oder Mindestbeträge gelten."
)
_ZUSAMMENFASSUNG_UMSETZUNG = {
    "Vermögensverwaltung": (
        "Wir setzen die Strategie so nahe wie möglich an den Zielwerten um; "
        "kleine Abweichungen innerhalb der vereinbarten Bandbreiten sind "
        "möglich."
    ),
    "Anlageberatung": (
        "Über die Umsetzung entscheiden Sie; auf Ihren Auftrag unterstützen "
        "wir Sie dabei, die Zielwerte so nahe wie möglich zu erreichen. Kleine "
        "Abweichungen innerhalb der vereinbarten Bandbreiten sind möglich."
    ),
}
_ZUSAMMENFASSUNG_SUBKLASSEN = {
    "Vermögensverwaltung": (
        "Massgebend sind die Gewichte der Anlageklassen. Innerhalb einer "
        "Anlageklasse dürfen wir im Rahmen des Vermögensverwaltungsauftrags "
        "und unter Beachtung Ihrer Präferenzen die Aufteilung auf "
        "Sub-Anlageklassen anpassen und Sub-Anlageklassen ersetzen oder "
        "ergänzen, auch durch solche, die in diesem Dokument nicht aufgeführt "
        "sind."
    ),
    "Anlageberatung": (
        "Massgebend sind die Gewichte der Anlageklassen. Änderungen innerhalb "
        "einer Anlageklasse, etwa bei den Sub-Anlageklassen oder Produkten, "
        "schlagen wir Ihnen vor; ausgeführt werden sie nur mit Ihrem Auftrag."
    ),
}
_ZUSAMMENFASSUNG_SUBKLASSEN_UNKNOWN = (
    "Massgebend sind die Gewichte der Anlageklassen. Wie Änderungen innerhalb "
    "einer Anlageklasse umgesetzt werden, richtet sich nach dem mit Ihnen "
    "abgeschlossenen Vertrag."
)


def zusammenfassung_paragraphs(mandate_type: str | None = None) -> list[str]:
    """Drei Absaetze: Grundlage, Zielwerte/Umsetzung und Sub-Anlageklassen,
    beide je Mandatstyp."""
    key = normalize_disclaimer_mandate_type(mandate_type)
    return [
        _ZUSAMMENFASSUNG_BASIS,
        " ".join(p for p in (_ZUSAMMENFASSUNG_ZIELWERTE, _ZUSAMMENFASSUNG_UMSETZUNG.get(key or "")) if p),
        _ZUSAMMENFASSUNG_SUBKLASSEN.get(key or "", _ZUSAMMENFASSUNG_SUBKLASSEN_UNKNOWN),
    ]

# H-310c (Glossar): die CAGR-Definition folgt der Kostenbasis des Laufs --
# netto nur mit abgezogenen Mandatsgebuehren, sonst «vor Mandatsgebühren».
CAGR_DEFINITION_NET = (
    "Jährliche Durchschnittsrendite mit Zinseszins (CAGR) im Median der "
    "simulierten Verläufe, gerechnet ohne Ein- und Auszahlungen, nach "
    "Mandatsgebühren gemäss Vereinbarung (Kostenbasis beim Ergebnis), vor "
    "Produktkosten (TER). Die Hälfte der Verläufe erzielt mehr, die andere "
    "Hälfte weniger."
)
CAGR_DEFINITION_GROSS = (
    "Jährliche Durchschnittsrendite mit Zinseszins (CAGR) im Median der "
    "simulierten Verläufe, gerechnet ohne Ein- und Auszahlungen, vor "
    "Mandatsgebühren (Kostenbasis beim Ergebnis) und vor Produktkosten (TER). "
    "Die Hälfte der Verläufe erzielt mehr, die andere Hälfte weniger."
)


# H-311 WM-01: der Satz zur Verteilungsform folgt dem, was gerechnet wurde
# (Zustand: services.return_moments.tail_distribution_state).
TAIL_STATE_TAIL = "tail"            # alle risikobehafteten Klassen mit Moment
TAIL_STATE_PARTIAL = "partial"      # nur ein Teil der Klassen
TAIL_STATE_LOGNORMAL = "lognormal"  # keine Klasse (oder Tail-Modell aus)
TAIL_STATE_UNKNOWN = "unknown"      # nicht belegbar (keine CMA im Bericht)
TAIL_TEXT_TAIL = (
    "Die Simulation rechnet mit schiefen Renditeverteilungen und häufigeren "
    "Extremverlusten als eine Normalverteilung."
)
TAIL_TEXT_PARTIAL = (
    "Die Simulation rechnet nur für einen Teil der Anlageklassen mit schiefen "
    "Renditeverteilungen und häufigeren Extremverlusten; für die übrigen "
    "unterstellt sie lognormale Renditen ohne zusätzliche Schiefe und ohne "
    "Fat Tails. Extremverluste können dort unterschätzt sein."
)
TAIL_TEXT_LOGNORMAL = (
    "Die Simulation unterstellt lognormale Renditen ohne zusätzliche Schiefe "
    "und ohne Fat Tails (häufigere Extremverluste). Extremverluste können "
    "deshalb unterschätzt sein."
)
TAIL_TEXT_UNKNOWN = (
    "Ob die Simulation schiefe Renditeverteilungen und häufigere "
    "Extremverluste berücksichtigt, ist für diesen Bericht nicht belegt; "
    "Extremverluste können unterschätzt sein."
)
_TAIL_TEXTS = {
    TAIL_STATE_TAIL: TAIL_TEXT_TAIL,
    TAIL_STATE_PARTIAL: TAIL_TEXT_PARTIAL,
    TAIL_STATE_LOGNORMAL: TAIL_TEXT_LOGNORMAL,
    TAIL_STATE_UNKNOWN: TAIL_TEXT_UNKNOWN,
}
def tail_distribution_text(state: str | None) -> str:
    return _TAIL_TEXTS.get(str(state or ""), TAIL_TEXT_UNKNOWN)


KENNZAHLEN_TITLE = "Erläuterungen zu den Kennzahlen"
KENNZAHLEN_DEFINITIONS = [
    (
        "Max. Drawdown",
        # H-311 WM-21: ausgewiesen wird der Median (mc ..._max_drawdown_p50_bps,
        # Karte «Median, simuliert»), nicht der Erwartungswert.
        # H-327 P1-5: gerechnet auf dem cashflow-neutralen Marktpfad
        # (portfolio_engine_mc_simulation, #AA-10), nicht auf dem Vermoegen.
        "Der grösste Rückgang des Werts von einem Höchststand bis zum "
        "nachfolgenden Tiefststand, in Prozent des Höchststands, gerechnet "
        "ohne Ein- und Auszahlungen. Ausgewiesen ist der Median des grössten "
        "simulierten Verlusts über alle simulierten Marktverläufe: In der "
        "Hälfte der Verläufe fällt der Rückgang grösser aus.",
    ),
    (
        "Median Rendite CAGR",
        # H-291 §4 (Codex): "nach Gebuehren" war ein falsches Netto.
        # R-00c (H-307 Q2): die Simulation zieht die Mandatsgebuehren der
        # Gebuehrenvereinbarung ab (ohne Vereinbarung brutto, sichtbar beim
        # Ergebnis); Produktkosten (TER) weiterhin nicht.
        CAGR_DEFINITION_NET,
    ),
    (
        "Erwartete Rendite",
        # H-291 §4 / R-00c: erwartete Rendite = vor TER (keine Produktauswahl
        # gebunden) und vor Gebuehren (portfolio_engine_cma._expected_metrics:
        # gewichtetes Mittel der Klassenrenditen der CMA).
        "Mittelwert der Jahresrendite aus den erwarteten Renditen der "
        "Anlageklassen gemäss unseren Kapitalmarktannahmen, ohne Ein- und "
        "Auszahlungen, vor Mandatsgebühren und vor Produktkosten (TER, keine "
        "Produktauswahl gebunden). Einzelne Jahre können deutlich besser oder "
        "schlechter ausfallen.",
    ),
    (
        "VaR",
        # H-327 P1-6/P2-1: nur das erste Jahr je Verlauf, cashflow-bereinigt;
        # die Engine weist den Verlust mit Untergrenze 0 aus
        # (portfolio_engine_mc_simulation: max(0, -Quantil)).
        "Die Rendite im ersten Jahr, die mit 95 % Wahrscheinlichkeit nicht "
        "unterschritten wird (Value-at-Risk), gemessen als 5-%-Quantil der "
        "simulierten Renditen im ersten Jahr, ohne Ein- und Auszahlungen. In "
        "5 von 100 simulierten Verläufen ist das erste Jahr schlechter; wie "
        "viel schlechter, sagt der VaR nicht. Liegt dieser Wert über null, "
        "wird 0 % ausgewiesen.",
    ),
    (
        "Standardabweichung",
        "Die Standardabweichung (Volatilität) misst, wie weit die "
        "Jahresrenditen typischerweise um ihren Mittelwert streuen. Je grösser "
        "sie ist, desto breiter liegen gute und schlechte Jahre auseinander. "
        "Sie beschreibt nur diese Streuung: " + TAIL_TEXT_UNKNOWN,
    ),
    (
        "Zielerreichung",
        # Leiste = achievement_score 0..100 (services/pdf/components/ziele_table.py,
        # 8 Segmente; portfolio_engine_payload._compute_goal_score: alpha je
        # Zielhaerte); Farbe = M-3-Status (core/goal_metric_contract.py,
        # Wilson-Untergrenze auf der Validierungsstichprobe).
        "Die Leiste zeigt je Ziel eine Punktzahl von 0 bis 100: die simulierte "
        "Wahrscheinlichkeit, das Ziel zu erreichen, verbunden mit dem "
        "Deckungsgrad (Anteil des Zielbetrags, der voraussichtlich gedeckt "
        "ist); wie stark die Wahrscheinlichkeit gegenüber dem Deckungsgrad "
        "zählt, hängt von der Wichtigkeit des Ziels ab. Die Farbe zeigt den "
        "Status, etwa erreichbar, knapp oder nicht erreichbar. «Erreichbar» "
        "gilt nur, wenn auch die vorsichtige Untergrenze der Wahrscheinlichkeit "
        "auf einer separaten, ausreichend grossen Prüfstichprobe die Schwelle "
        "erreicht.",
    ),
    (
        # R-00d (H-307 Q4): Etikett = core/goal_metric_contract.GOAL_SHORTFALL_LABEL;
        # der gespeicherte Wert ist nominal zur Faelligkeit, nicht auf heute abgezinst.
        "Fehlbetrag im ungünstigen Szenario (P25)",
        "Der Fehlbetrag ist die Differenz zwischen dem Zielbetrag und dem "
        "Wert, der in 75 % der simulierten Verläufe mindestens erreicht wird "
        "(25. Perzentil; drei Viertel aller Verläufe sind besser). Er ist ein "
        "nominaler Betrag zum Zeitpunkt der Fälligkeit und nicht auf heute "
        "abgezinst; ein real definiertes Ziel ist bis zur Fälligkeit mit der "
        "Teuerung fortgeschrieben.",
    ),
]


def kennzahlen_definitions(
    cost_basis_status: str | None = None, *, tail_state: str | None = None,
) -> list[tuple[str, str]]:
    """Glossar des Laufs. H-310c: CAGR netto nur bei ``net_of_mandate_fees``,
    sonst «vor Mandatsgebühren». H-311 WM-01: der Satz zur Verteilungsform
    passt zum gerechneten Zustand (``tail_state``)."""
    tail_text = tail_distribution_text(tail_state)
    net = cost_basis_status == "net_of_mandate_fees"

    def _text(label: str, text: str) -> str:
        if not net and text == CAGR_DEFINITION_NET:
            text = CAGR_DEFINITION_GROSS
        if label == "Standardabweichung":
            text = text.replace(TAIL_TEXT_UNKNOWN, tail_text)
        return text

    return [
        (label, _text(label, text))
        for label, text in KENNZAHLEN_DEFINITIONS
    ]


DISCLAIMER_TITLE = "Rechtliche Hinweise"  # R-00d (CIO 24.12.): kein englischer Titel im Kundendokument

# H7 C-3 (Compliance-Audit 2026-11-07, Luecke 3): Disclaimer je Mandatstyp und
# Jurisdiktion. Der fruehere Einheitstext nannte unabhaengig vom Mandat den
# "Vermoegensverwaltungsauftrag", verneinte eine "Anlageberatung im
# rechtlichen Sinne" (auch bei Beratungsmandaten), schloss die Haftung fuer
# Verluste pauschal aus (OR 100 Abs. 1: Freizeichnung fuer grobe Fahrlaessig-
# keit/Vorsatz nichtig) und beschraenkte den Adressatenkreis auf Wohnsitz
# Schweiz, obwohl DE-Mandate moeglich sind.
# WORTLAUT VORLAEUFIG: vor dem ersten echten Mandat durch Compliance/Recht
# gegenlesen lassen (Dok. 104, Entscheid). Keine Normzitate im Kundentext.

_DISCLAIMER_SERVICE = {
    "Vermögensverwaltung": (
        "Der Teil «Ihre persönliche Anlagestrategie» hält die mit Ihnen "
        "vereinbarte Strategie fest; er ist Bestandteil des "
        "Vermögensverwaltungsauftrags. Der Teil «Ihre persönliche "
        "Ausgangslage» gehört nicht zum Vertrag, er gibt Ihre Angaben und "
        "unsere Einschätzung wieder."
    ),
    "Anlageberatung": (
        "Dieses Dokument enthält unsere persönliche Empfehlung im Rahmen des "
        "mit Ihnen vereinbarten Anlageberatungsauftrags. Die Anlageentscheide "
        "treffen Sie selbst; ohne Ihren Auftrag führen wir keine "
        "Transaktionen aus. Der Teil «Ihre persönliche Ausgangslage» gibt "
        "Ihre Angaben und unsere Einschätzung wieder."
    ),
    "Finanzplanung": (
        "Dieses Dokument entstand im Rahmen des mit Ihnen vereinbarten "
        "Finanzplanungsauftrags und hält Ihre Angaben, unsere Einschätzung und "
        "unsere Empfehlung fest. Ein Auftrag zur Vermögensverwaltung ist damit "
        "nicht verbunden. Enthält das Dokument persönliche Empfehlungen zu "
        "Finanzinstrumenten, gelten dafür die Pflichten der Anlageberatung."
    ),
    "Reporting only": (
        "Dieses Dokument entstand im Rahmen des mit Ihnen vereinbarten "
        "Reporting-Auftrags und dient Ihrer Information. Eine Anlageberatung "
        "oder Vermögensverwaltung erbringen wir nur, wenn sie gesondert "
        "vereinbart ist."
    ),
}
_DISCLAIMER_SERVICE_UNKNOWN = (
    "Art und Umfang unserer Dienstleistung ergeben sich aus dem mit Ihnen "
    "abgeschlossenen Vertrag. Der Teil «Ihre persönliche Ausgangslage» gibt "
    "Ihre Angaben und unsere Einschätzung wieder."
)
_DISCLAIMER_MANDATE_TYPE_ALIASES = {
    "vermögensverwaltung": "Vermögensverwaltung",
    "vermoegensverwaltung": "Vermögensverwaltung",
    "anlageberatung": "Anlageberatung",
    "finanzplanung": "Finanzplanung",
    "reporting only": "Reporting only",
}

# Keine pauschale Haftungsfreizeichnung (OR 100): Sorgfalt, Grundlagen und
# "keine Garantie" sachlich; die Haftung folgt Vertrag und Gesetz.
_DISCLAIMER_CARE = (
    "Wir haben dieses Dokument sorgfältig erstellt. Es stützt sich auf Ihre "
    "Angaben und auf Annahmen über die künftige Entwicklung der Märkte. Für "
    "das Erreichen Ihrer Ziele und für eine bestimmte Wertentwicklung "
    "übernehmen wir keine Garantie. Unsere Haftung richtet sich nach dem mit "
    "Ihnen abgeschlossenen Vertrag und den gesetzlichen Bestimmungen."
)
# H-327: der Backtest stuetzt sich auf historische Kurse, nicht auf Annahmen
# ueber die kuenftigen Maerkte.
_DISCLAIMER_CARE_BACKTEST = (
    "Wir haben dieses Dokument sorgfältig erstellt. Für eine bestimmte "
    "Wertentwicklung übernehmen wir keine Garantie. Unsere Haftung richtet "
    "sich nach dem mit Ihnen abgeschlossenen Vertrag und den gesetzlichen "
    "Bestimmungen."
)
# PK-01: Risiko- und Prognosehinweis in eigener Fassung (Modellrechnung,
# Kursrisiko bis Totalverlust, Vergangenheit kein Massstab).
_DISCLAIMER_RISKS = (
    "Kurse und Erträge von Anlagen können steigen und fallen; Verluste bis "
    "zum Totalverlust des eingesetzten Kapitals sind möglich. Bei Anlagen in "
    "anderen Währungen als der Referenzwährung beeinflusst zusätzlich der "
    "Wechselkurs den Wert. Aus vergangenen Wertentwicklungen lässt sich die "
    "künftige Entwicklung nicht ableiten."
)
_DISCLAIMER_FORWARD_LOOKING = (
    "Simulationen, Verläufe und die daraus abgeleiteten Werte in diesem "
    "Dokument sind Modellrechnungen auf Grundlage von Annahmen zum "
    "Erstellungsdatum, keine Zusagen. Die tatsächliche Entwicklung kann "
    "deutlich davon abweichen. " + _DISCLAIMER_RISKS
)
# H-327: der Backtest rechnet mit historischen Renditen, nicht mit Annahmen
# ueber die Zukunft.
_DISCLAIMER_HISTORICAL = (
    "Die Werte dieses Backtests sind Modellrechnungen mit historischen "
    "Renditen; sie zeigen keine tatsächlich erzielte Wertentwicklung und sind "
    "keine Zusage. " + _DISCLAIMER_RISKS
)
# PK-01: Bezugsstellen der Fondsunterlagen. Die Kontaktadresse ist die der
# Beraterin bzw. des Beraters (das Deckblatt zeigt sie nur, wenn das
# Beraterprofil sie fuehrt -- deshalb kein Verweis auf das Deckblatt).
_DISCLAIMER_FUND_DOCUMENTS = {
    "CH": (
        "Prospekt, Fondsvertrag bzw. Statuten, Basisinformationsblatt sowie "
        "Jahres- und Halbjahresberichte der eingesetzten kollektiven "
        "Kapitalanlagen erhalten Sie kostenlos auf Papier oder elektronisch: "
        "bei Ihrer Beraterin bzw. Ihrem Berater, bei der jeweiligen "
        "Fondsleitung bzw. Investmentgesellschaft mit variablem Kapital (SICAV) "
        "in der Schweiz und, für Fonds mit Sitz im Ausland, beim Vertreter in "
        "der Schweiz. Vertreter und Zahlstelle eines ausländischen Fonds sind "
        "in dessen Unterlagen genannt."
    ),
    "DE": (
        "Verkaufsprospekt, Basisinformationsblatt sowie Jahres- und "
        "Halbjahresberichte der eingesetzten Investmentfonds erhalten Sie "
        "kostenlos auf Papier oder elektronisch bei Ihrer Beraterin bzw. "
        "Ihrem Berater und bei der jeweiligen Verwaltungsgesellschaft."
    ),
}
_DISCLAIMER_FUND_DOCUMENTS_OTHER = (
    "Prospekt, Basisinformationsblatt sowie Jahres- und Halbjahresberichte "
    "der eingesetzten Fonds erhalten Sie kostenlos auf Papier oder "
    "elektronisch bei Ihrer Beraterin bzw. Ihrem Berater und bei der "
    "jeweiligen Fondsgesellschaft."
)
_DISCLAIMER_DOMICILE = {
    "CH": (
        "Dieses Dokument ist für die Kundin bzw. den Kunden dieses Mandats "
        "mit Wohnsitz in der Schweiz bestimmt; rechtliche und steuerliche "
        "Hinweise beziehen sich auf die Schweiz."
    ),
    "DE": (
        "Dieses Dokument ist für die Kundin bzw. den Kunden dieses Mandats "
        "mit Wohnsitz in Deutschland bestimmt. Ob ein aufgeführtes Produkt in "
        "Deutschland vertrieben und erworben werden darf, ist vor dem Kauf je "
        "Produkt zu prüfen."
    ),
}
_DISCLAIMER_DOMICILE_OTHER = (
    "Dieses Dokument ist für die Kundin bzw. den Kunden dieses Mandats "
    "bestimmt. Ob ein aufgeführtes Produkt im Wohnsitzstaat vertrieben und "
    "erworben werden darf, ist vor dem Kauf je Produkt zu prüfen."
)
# PK-01 / H-327 P2-7: US-Beschraenkung fuer kollektive Kapitalanlagen und
# strukturierte Produkte; Einzeltitel tragen ihre eigenen Beschraenkungen.
# Wortlaut zur Pruefung durch Recht (Dok. 104).
_DISCLAIMER_US_PERSONS = (
    "Die aufgeführten kollektiven Kapitalanlagen und strukturierten Produkte "
    "sind nicht für US-Personen bestimmt: Wer nach US-Recht als US-Person "
    "gilt oder in den USA steuerpflichtig ist, darf sie weder direkt noch "
    "indirekt erwerben, und sie dürfen nicht auf solche Personen übertragen "
    "werden. Für einzelne Aktien und Anleihen gelten die "
    "Erwerbsbeschränkungen des jeweiligen Instruments."
)


def normalize_disclaimer_mandate_type(mandate_type: str | None) -> str | None:
    key = str(mandate_type or "").strip().casefold()
    return _DISCLAIMER_MANDATE_TYPE_ALIASES.get(key)


def normalize_disclaimer_jurisdiction(jurisdiction: str | None) -> str:
    """Erwartet den bereits aufgeloesten Laendercode (N-884-02: Aufloesung
    nur ueber den zentralen Resolver, services/pdf/base.py::
    resolve_pdf_jurisdiction -> jurisdictions.resolve). Kein eigener
    CH-Rueckgriff: fehlt der Code, bleibt der Text neutral."""
    code = str(jurisdiction).strip().upper() if jurisdiction is not None else ""
    return code if code in _DISCLAIMER_DOMICILE else "OTHER"


# H-327 P2-9: das Backtest-PDF hat keine Teile «Ausgangslage»/«Anlagestrategie».
_DISCLAIMER_SERVICE_BACKTEST = (
    "Dieser Backtest zeigt, wie sich die Strategie mit historischen Kursen "
    "entwickelt hätte, und dient Ihrer Information. Art und Umfang unserer "
    "Dienstleistung ergeben sich aus dem mit Ihnen abgeschlossenen Vertrag."
)
DOCUMENT_STRATEGY = "anlagestrategie"
DOCUMENT_BACKTEST = "backtest"


def disclaimer_paragraphs(
    mandate_type: str | None, jurisdiction: str | None, *, document: str = DOCUMENT_STRATEGY,
) -> list[str]:
    """Disclaimer-Absaetze fuer Mandatstyp x Jurisdiktion (H7 C-3) und
    Dokument (H-327: der Backtest nennt keine Teile der Anlagestrategie)."""
    service_key = normalize_disclaimer_mandate_type(mandate_type)
    service = _DISCLAIMER_SERVICE.get(service_key) if service_key else None
    care = _DISCLAIMER_CARE
    if document == DOCUMENT_BACKTEST:
        service, care = _DISCLAIMER_SERVICE_BACKTEST, _DISCLAIMER_CARE_BACKTEST
    code = normalize_disclaimer_jurisdiction(jurisdiction)
    return [
        f"{service or _DISCLAIMER_SERVICE_UNKNOWN} {care}",
        _DISCLAIMER_HISTORICAL if document == DOCUMENT_BACKTEST else _DISCLAIMER_FORWARD_LOOKING,
        _DISCLAIMER_FUND_DOCUMENTS.get(code, _DISCLAIMER_FUND_DOCUMENTS_OTHER),
        f"{_DISCLAIMER_DOMICILE.get(code, _DISCLAIMER_DOMICILE_OTHER)} {_DISCLAIMER_US_PERSONS}",
    ]


# Neutraler CH-Standard (Mandatstyp unbekannt); Referenz im CH-Pack.
DISCLAIMER_TEXT = disclaimer_paragraphs(None, "CH")
# Zusammenfassung ohne Mandatstyp (neutrale Fassung des dritten Absatzes).
ZUSAMMENFASSUNG_TEXT = zusammenfassung_paragraphs(None)


# PK-01: eigene Zeile, ohne unbelegte Erfahrungsangabe (gilt fuer jede Firma).
COVER_TAGLINE = (
    "Ihre Ziele, Ihr Vermögen, Ihre Strategie: nachvollziehbar berechnet und "
    "mit Ihnen besprochen."
)


# Neutrale Default-Berater-Kontaktdaten (Berater-Profil ueberschreibt im
# PDFContext). KEINE Marken-Eigennamen — der Berater pflegt seine eigene
# Org-Adresse in seinem Profil.
DEFAULT_ADVISOR_ORG = ""
DEFAULT_ADVISOR_STREET = ""
DEFAULT_ADVISOR_POSTAL = ""
DEFAULT_ADVISOR_PHONE = ""
DEFAULT_ADVISOR_EMAIL = ""
DEFAULT_ADVISOR_WEBSITE = ""
