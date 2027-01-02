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

# H-335 F3 / H-340 C-H340-05: Herkunft der Mandatsgebuehren -- dieselbe Quelle
# wie das Kostenbasis-Etikett beim Ergebnis (core.fee_agreement, reines Blatt).
from core.customer_terms import MAX_DRAWDOWN_LABEL  # H-350 A3: ein Begriff mit Bericht und Kennzahlen
from core.customer_terms import mandate_role_texts
from core.fee_agreement import forecast_fee_origin_phrase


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
_INVESTITIONSANSATZ_SIMULATION = (
    "Eine Simulation vieler möglicher Marktverläufe zeigt, wie gut die Strategie "
    "Ihre Ziele erreicht, unter Berücksichtigung Ihres Vermögens und Ihrer "
    "geplanten Ein- und Auszahlungen."
)
# Kostenbasis der Simulation: dieselbe Regel wie kennzahlen_definitions
# (netto nur bei FORECAST_COST_NET, sonst brutto). H-331 N11 / H-335 F3 /
# H-340 C-H340-05: die Herkunft steht im selben Begriff wie im Etikett beim
# Ergebnis -- «gemäss Vereinbarung (Mandat)» nur mit dokumentierter
# Mandatsvereinbarung, sonst «gemäss Firmenvorgabe» bzw. «(Herkunft nicht
# dokumentiert)».
def fee_agreement_phrase(fee_origin: str | None, *, suffix: str = "") -> str:
    """Herkunftsbegriff fuer Investitionsansatz und Glossar
    (= core.fee_agreement.forecast_fee_origin_phrase)."""
    return forecast_fee_origin_phrase(fee_origin, suffix=suffix)


def _kosten_net(fee_origin: str | None) -> str:
    return (
        f"Die Mandatsgebühren {fee_agreement_phrase(fee_origin)} sind dabei "
        "abgezogen, die Produktkosten (TER) nicht."
    )


_INVESTITIONSANSATZ_KOSTEN_GROSS = (
    "Mandatsgebühren und Produktkosten (TER) sind dabei nicht abgezogen."
)

# Herleitung je gespeichertem Entscheid (services/optimizer/solver.py
# _significance_vs_house_anchor, services/optimizer/house_prior.py). Gelesen
# wird der Entscheid in services/pdf/base.optimization_disclosure_state (dort,
# damit Router und Dokumente keinen zusaetzlichen Import brauchen); die Werte
# muessen diesen Konstanten entsprechen (Test). H-331: jeder Zustand hat einen
# Satz, auch «unknown» (N2); Gruende werden nie mit «oder» geraten (N4).
OPTIMIZATION_HOUSE_ONLY = "house_only"            # Hausmatrix, nicht optimiert
OPTIMIZATION_HOUSE_FALLBACK = "house_fallback"    # Optimierung verworfen (Fallback)
OPTIMIZATION_MANUAL = "manual"                    # Quoten vom Berater gesetzt
OPTIMIZATION_HOUSE_PRIOR = "house_prior"          # Hausmatrix als Anker, Holdout: nicht schlechter
OPTIMIZATION_HOUSE_PRIOR_UNTESTED = "house_prior_untested"  # Anker, Holdout-Pruefung aus
OPTIMIZATION_NO_DEVIATION = "no_deviation"        # Optimierung = Hausstrategie
OPTIMIZATION_HOUSE_KEPT = "house_kept"            # Abweichung auf dem Holdout nicht bestaetigt
OPTIMIZATION_HOUSE_KEPT_UNVERIFIED = "house_kept_unverified"  # kein Holdout -> fail-closed
OPTIMIZATION_SIGNIFICANT = "optimizer_significant"  # Ziele gesichert besser
OPTIMIZATION_RISK_VARIANT = "optimizer_risk_measure"  # Risikomass gesichert besser
OPTIMIZATION_UNTESTED = "optimizer_untested"      # nicht geprueft, Grund nicht belegt
OPTIMIZATION_UNTESTED_NO_ANCHOR = "optimizer_untested_no_anchor"  # kein zulaessiger Anker
OPTIMIZATION_UNTESTED_DISABLED = "optimizer_untested_disabled"    # Pruefung ausgeschaltet
OPTIMIZATION_UNKNOWN = "unknown"                  # nicht belegt -> neutraler Satz

_HAUSSTRATEGIE_ALS_AUSGANGSPUNKT = (
    "Ausgangspunkt ist die Hausstrategie für Ihr Risikoprofil, angepasst an "
    "Ihre Präferenzen und Vorgaben."
)
_OPTIMIZATION_TEXTS = {
    OPTIMIZATION_HOUSE_ONLY: (
        "Die empfohlene Aufteilung ist die so angepasste Hausstrategie; sie "
        "wurde nicht zusätzlich optimiert."
    ),
    OPTIMIZATION_HOUSE_FALLBACK: (
        "Die empfohlene Aufteilung ist die so angepasste Hausstrategie; eine "
        "zusätzliche Optimierung wurde nicht angewendet."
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
    OPTIMIZATION_HOUSE_KEPT_UNVERIFIED: (
        "Eine optimierte Abweichung wurde nicht übernommen, weil sie nicht auf "
        "einer separaten Prüfstichprobe von Marktverläufen geprüft werden "
        "konnte; massgebend ist die Hausstrategie."
    ),
    OPTIMIZATION_SIGNIFICANT: (
        "Die Aufteilung weicht von der Hausstrategie ab, weil sie Ihre Ziele "
        "auf einer separaten Prüfstichprobe von Marktverläufen, die für die "
        "Suche nicht verwendet wurde, statistisch gesichert besser erreicht."
    ),
    OPTIMIZATION_RISK_VARIANT: (
        "Die Aufteilung weicht von der Hausstrategie ab, weil sie auf einer "
        "separaten Prüfstichprobe von Marktverläufen {zielgroesse} statistisch "
        "gesichert und deutlich verbessert, ohne dass Ihre Ziele statistisch "
        "gesichert schlechter erreicht werden."
    ),
    OPTIMIZATION_UNTESTED: (
        "Die Aufteilung wurde zusätzlich optimiert. Ob sie Ihre Ziele besser "
        "erreicht als die Hausstrategie, wurde nicht geprüft; massgebend ist "
        "die optimierte Aufteilung."
    ),
    OPTIMIZATION_UNTESTED_NO_ANCHOR: (
        "Die Aufteilung wurde mit einer Optimierung für Ihre Vorgaben "
        "bestimmt. Ob sie Ihre Ziele besser erreicht als die Hausstrategie, "
        "liess sich nicht prüfen, weil keine Fassung der Hausstrategie "
        "vorlag, die Ihre Vorgaben einhält; massgebend ist die optimierte "
        "Aufteilung."
    ),
    OPTIMIZATION_UNTESTED_DISABLED: (
        "Die Aufteilung wurde zusätzlich optimiert. Ob sie Ihre Ziele besser "
        "erreicht als die Hausstrategie, wurde nicht geprüft, weil die "
        "Prüfung für diesen Lauf ausgeschaltet war; massgebend ist die "
        "optimierte Aufteilung."
    ),
    OPTIMIZATION_UNKNOWN: (
        "Für diese Strategie ist nicht dokumentiert, ob die Aufteilung "
        "zusätzlich optimiert wurde; massgebend ist die im Teil «Ihre "
        "persönliche Anlagestrategie» festgehaltene Aufteilung."
    ),
}
# Ohne zulaessigen Anker war die Hausstrategie nicht der Ausgangspunkt; ohne
# belegten Entscheid (unknown, untested ohne Grund) ist er nicht belegt (H-335 F2).
_STATES_WITHOUT_HOUSE_START = frozenset({
    OPTIMIZATION_UNTESTED_NO_ANCHOR, OPTIMIZATION_UNTESTED, OPTIMIZATION_UNKNOWN,
})

# H-335 F1: was die Variante verbessert, je Zielfunktion
# (config.OBJECTIVE_CUSTOMER_LABELS). Risikomasse senken ein Risiko;
# max_return erhoeht die erwartete Rendite im Risikobudget -- das ist eine
# Zielgroesse, kein Risikomass. Ein Test haelt jede Zielfunktion zugeordnet.
OBJECTIVE_RISK_MEASURE_MODES = frozenset({"cvar_return", "max_drawdown", "min_volatility"})
OBJECTIVE_TARGET_MODES = frozenset({"max_return"})


def _variant_measure(objective_mode: str | None, label: str) -> str:
    noun = "das gewählte Risikomass" if objective_mode in OBJECTIVE_RISK_MEASURE_MODES else "die gewählte Zielgrösse"
    return f"{noun} ({label})" if label else noun

# H-331 N3/N12: Strategietreue und Ueberpruefung je Mandatstyp. Die
# Bandbreitenpruefung laeuft nur auf Anstoss (routers/review.py
# system-refresh); in der Vermoegensverwaltung verneinen wir nur die Steuerung
# nach der Marktlage, nicht jede Sorgfalt des Verwalters.
_STRATEGIETREUE_WIRKUNG = (
    "Über lange Zeiträume bestimmt vor allem die Aufteilung auf die "
    "Anlageklassen, wie stark ein breit gestreutes Vermögen schwankt und was "
    "es abwirft. Häufige Umschichtungen kosten dagegen Geld und verbessern "
    "das Ergebnis selten."
)
_INVESTITIONSANSATZ_STRATEGIETREUE = {
    "Vermögensverwaltung": (
        "Wir bleiben bei der vereinbarten Strategie. Auf kurzfristige "
        "Marktbewegungen reagieren wir nicht; Markt-Timing, taktische "
        "Umschichtungen und Wetten auf Prognosen gehören nicht zu unserem "
        "Ansatz. " + _STRATEGIETREUE_WIRKUNG
    ),
    "Anlageberatung": (
        "Wir empfehlen Ihnen, bei der vereinbarten Strategie zu bleiben. Auf "
        "kurzfristige Marktbewegungen hin empfehlen wir keine Umschichtungen; "
        "Markt-Timing, taktische Umschichtungen und Wetten auf Prognosen "
        "gehören nicht zu unserem Ansatz. " + _STRATEGIETREUE_WIRKUNG
    ),
}
_INVESTITIONSANSATZ_STRATEGIETREUE_OTHER = (
    "Die Strategie ist langfristig ausgerichtet; Markt-Timing, taktische "
    "Umschichtungen und Wetten auf Prognosen gehören nicht zu unserem "
    "Ansatz. " + _STRATEGIETREUE_WIRKUNG
)
_UEBERPRUEFUNG_ANLASS = (
    "Die Strategie gilt, solange sich Ihre Verhältnisse nicht wesentlich "
    "ändern. Wir überprüfen sie mit Ihnen bei der periodischen "
    "Aktualisierung der Eignungsprüfung und wenn Sie uns eine Veränderung "
    "melden, etwa einen Stellenwechsel, die Pensionierung, eine Erbschaft, "
    "neue Ziele oder einen anderen Anlagehorizont."
)
# H-335 F5: kein behaupteter Vertragsinhalt -- was wir tun, und der Vertrag
# ist massgebend.
_UEBERPRUEFUNG_KEINE_UEBERWACHUNG = (
    "Wir überwachen Ihr Depot nicht laufend; massgebend ist Ihr Vertrag."
)
_INVESTITIONSANSATZ_UEBERPRUEFUNG = {
    # H-335 F4: weder bei noch zwischen den Ueberpruefungen nach der Marktlage.
    "Vermögensverwaltung": (
        _UEBERPRUEFUNG_ANLASS + " Wir richten Ihr Depot nicht nach der "
        "Marktlage aus; bei diesen Überprüfungen vergleichen wir es mit den "
        "vereinbarten Bandbreiten. Die Gewichte der Anlageklassen ändern wir "
        "nicht ohne Ihre Zustimmung."
    ),
    "Anlageberatung": (
        _UEBERPRUEFUNG_ANLASS + " Bei diesen Überprüfungen vergleichen wir "
        "Ihr Depot mit den vereinbarten Bandbreiten. "
        + _UEBERPRUEFUNG_KEINE_UEBERWACHUNG + " Änderungen der Gewichte "
        "führen wir nur mit Ihrem Auftrag aus."
    ),
}
# Finanzplanung / Reporting only: keine Eignungspruefungs- oder Depotpflicht.
_UEBERPRUEFUNG_ANLASS_OTHER = (
    "Die Strategie gilt, solange sich Ihre Verhältnisse nicht wesentlich "
    "ändern. Melden Sie uns Veränderungen, etwa einen Stellenwechsel, die "
    "Pensionierung, eine Erbschaft, neue Ziele oder einen anderen "
    "Anlagehorizont. Wann die Strategie überprüft wird, richtet sich nach "
    "dem mit Ihnen abgeschlossenen Vertrag"
)
_INVESTITIONSANSATZ_UEBERPRUEFUNG_SERVICE = (
    _UEBERPRUEFUNG_ANLASS_OTHER + ". " + _UEBERPRUEFUNG_KEINE_UEBERWACHUNG
)
# Mandatstyp unbekannt: keine Aussage, ob eine Ueberwachung vereinbart ist.
_INVESTITIONSANSATZ_UEBERPRUEFUNG_UNKNOWN = _UEBERPRUEFUNG_ANLASS_OTHER + "."
_INVESTITIONSANSATZ_GARANTIE = (
    "Ob Ihre Ziele erreicht werden, hängt von der künftigen Entwicklung "
    "der Finanzmärkte ab, die niemand vorhersagen kann. Eine Garantie für "
    "das Erreichen der Ziele gibt es deshalb nicht."
)


# pk69d (H-363 W-1, wie C-H355-05) / pk69e (A1182b P1-1): zwei Nachweise.
# «dem mit Ihnen abgeschlossenen Vertrag» und «massgebend ist Ihr Vertrag» nur
# mit Vertragsabschluss (Kundenunterschrift auf dem Vertrag,
# recommendation_release_gate.contract_concluded_for, ctx.contract_concluded);
# «vereinbarte Strategie/Bandbreiten» zusaetzlich nur, wenn der Kunde genau diese
# Fassung unterschrieben hat (strategy_agreed_for, ctx.strategy_wording_agreed).
# Sonst «dieser Strategie» bzw. «den Bandbreiten dieser Strategie». Die einzige
# Weiche fuer diese Woerter in Strategie-Texten (Waechter in test_pk69c/e).
_UNAGREED_STRATEGY_WORDING: tuple[tuple[str, str], ...] = (
    ("der vereinbarten Strategie", "dieser Strategie"),
    ("vereinbarten Bandbreiten", "Bandbreiten dieser Strategie"),
    # Vermoegensverwaltung, Rechtliche Hinweise: Vertrag abgeschlossen, diese
    # Fassung aber (noch) nicht vom Kunden unterschrieben.
    ("hält die mit Ihnen vereinbarte Strategie fest; er ist Bestandteil des "
     "Vermögensverwaltungsauftrags",
     "beschreibt die für Sie berechnete Strategie; verbindlicher Teil Ihres "
     "Vermögensverwaltungsauftrags wird er erst mit Ihrer Unterschrift unter diese Fassung"),
)
_PRE_CONTRACT_WORDING: tuple[tuple[str, str], ...] = (
    ("richtet sich nach dem mit Ihnen abgeschlossenen Vertrag",
     "richtet sich nach dem Vertrag, sobald er abgeschlossen ist"),
    ("massgebend ist Ihr Vertrag", "massgebend ist der Vertrag, sobald er abgeschlossen ist"),
)


def contract_wording(text: str, contract_concluded: bool, *, strategy_agreed: bool = False) -> str:
    """Vertrags- und Vereinbarungswortlaut nur mit Nachweis; ohne Nachweis die
    neutrale Form. ``strategy_agreed`` gilt nur zusammen mit ``contract_concluded``."""
    pairs: tuple[tuple[str, str], ...] = ()
    if not (contract_concluded and strategy_agreed):
        pairs += _UNAGREED_STRATEGY_WORDING
    if not contract_concluded:
        pairs += _PRE_CONTRACT_WORDING
    for agreed, neutral in pairs:
        text = text.replace(agreed, neutral)
    return text


def optimization_text(
    state: str | None, *, objective_label: str | None = None, objective_mode: str | None = None,
) -> str:
    """Satz zur Herleitung je Entscheid; nie leer (H-331 N2: unbekannt ->
    neutraler Satz). ``objective_label`` benennt, was die Variante verbessert
    (N5); ``objective_mode`` entscheidet Risikomass oder Zielgroesse (H-335 F1,
    unbekannt: neutral «Zielgrösse»)."""
    text = _OPTIMIZATION_TEXTS.get(str(state or ""), _OPTIMIZATION_TEXTS[OPTIMIZATION_UNKNOWN])
    label = str(objective_label or "").strip()
    return text.replace("{zielgroesse}", _variant_measure(objective_mode, label))


def investitionsansatz_paragraphs(
    currency: str | None = None,
    *,
    mandate_type: str | None = None,
    cost_basis_status: str | None = None,
    fee_origin: str | None = None,
    optimization_state: str | None = None,
    objective_label: str | None = None,
    objective_mode: str | None = None,
    contract_concluded: bool = False,
    strategy_agreed: bool = False,
) -> list[str]:
    """Investitionsansatz des Laufs (H-327/H-331): Kostenbasis wie im Glossar,
    Herleitung wie gespeichert, Strategietreue und Ueberpruefung je
    Mandatstyp. pk69d: «vereinbart» nur mit Vertragsnachweis (``contract_wording``)."""
    if cost_basis_status == "net_of_mandate_fees":
        kosten = _kosten_net(fee_origin)
    else:
        kosten = _INVESTITIONSANSATZ_KOSTEN_GROSS
    state = optimization_state if optimization_state in _OPTIMIZATION_TEXTS else OPTIMIZATION_UNKNOWN
    start = "" if state in _STATES_WITHOUT_HOUSE_START else _HAUSSTRATEGIE_ALS_AUSGANGSPUNKT
    herleitung = " ".join(
        part for part in (
            "So entsteht die Empfehlung:",
            start,
            _INVESTITIONSANSATZ_SIMULATION,
            kosten,
            optimization_text(optimization_state, objective_label=objective_label,
                              objective_mode=objective_mode),
        ) if part
    )
    key = normalize_disclaimer_mandate_type(mandate_type) or ""
    if key in _INVESTITIONSANSATZ_UEBERPRUEFUNG:
        ueberpruefung = _INVESTITIONSANSATZ_UEBERPRUEFUNG[key]
    elif key:
        ueberpruefung = _INVESTITIONSANSATZ_UEBERPRUEFUNG_SERVICE
    else:
        ueberpruefung = _INVESTITIONSANSATZ_UEBERPRUEFUNG_UNKNOWN
    return [contract_wording(text, contract_concluded, strategy_agreed=strategy_agreed) for text in (
        with_reference_currency(_INVESTITIONSANSATZ_ZIEL, currency),
        herleitung,
        _INVESTITIONSANSATZ_STRATEGIETREUE.get(key, _INVESTITIONSANSATZ_STRATEGIETREUE_OTHER),
        ueberpruefung,
        _INVESTITIONSANSATZ_GARANTIE,
    )]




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
# pk69c (Koordinator 29.12.): «im Rahmen des Vermögensverwaltungsauftrags»
# nur mit Vertragsnachweis des Mandats (pk69f: recommendation_release_gate.
# contract_concluded_for, Kundenunterschrift; ctx.contract_concluded); sonst
# als Bedingung formuliert.
_ZUSAMMENFASSUNG_SUBKLASSEN_PRE_CONTRACT = {
    "Vermögensverwaltung": (
        "Massgebend sind die Gewichte der Anlageklassen. Innerhalb einer "
        "Anlageklasse dürfen wir nach Abschluss des "
        "Vermögensverwaltungsauftrags und unter Beachtung Ihrer Präferenzen "
        "die Aufteilung auf Sub-Anlageklassen anpassen und Sub-Anlageklassen "
        "ersetzen oder ergänzen, auch durch solche, die in diesem Dokument "
        "nicht aufgeführt sind."
    ),
}
_ZUSAMMENFASSUNG_SUBKLASSEN_UNKNOWN = (
    "Massgebend sind die Gewichte der Anlageklassen. Wie Änderungen innerhalb "
    "einer Anlageklasse umgesetzt werden, richtet sich nach dem mit Ihnen "
    "abgeschlossenen Vertrag."
)
_ZUSAMMENFASSUNG_SUBKLASSEN_UNKNOWN_PRE_CONTRACT = (
    "Massgebend sind die Gewichte der Anlageklassen. Wie Änderungen innerhalb "
    "einer Anlageklasse umgesetzt werden, richtet sich nach dem Vertrag, "
    "sobald er abgeschlossen ist."
)


def zusammenfassung_paragraphs(mandate_type: str | None = None, *,
                               contract_concluded: bool = False,
                               strategy_agreed: bool = False) -> list[str]:
    """Drei Absaetze: Grundlage, Zielwerte/Umsetzung und Sub-Anlageklassen,
    beide je Mandatstyp. pk69c: ohne Vertragsnachweis des Mandats
    (``contract_concluded`` False, Vorgabe) nie ein bestehender Auftrag."""
    key = normalize_disclaimer_mandate_type(mandate_type)
    if contract_concluded:
        sub = _ZUSAMMENFASSUNG_SUBKLASSEN.get(key or "", _ZUSAMMENFASSUNG_SUBKLASSEN_UNKNOWN)
    elif key in _ZUSAMMENFASSUNG_SUBKLASSEN_PRE_CONTRACT:
        sub = _ZUSAMMENFASSUNG_SUBKLASSEN_PRE_CONTRACT[key]
    else:
        sub = _ZUSAMMENFASSUNG_SUBKLASSEN.get(key or "", _ZUSAMMENFASSUNG_SUBKLASSEN_UNKNOWN_PRE_CONTRACT)
    return [contract_wording(text, contract_concluded, strategy_agreed=strategy_agreed) for text in (
        _ZUSAMMENFASSUNG_BASIS,
        " ".join(p for p in (_ZUSAMMENFASSUNG_ZIELWERTE, _ZUSAMMENFASSUNG_UMSETZUNG.get(key or "")) if p),
        sub,
    )]

# H-310c (Glossar): die CAGR-Definition folgt der Kostenbasis des Laufs --
# netto nur mit abgezogenen Mandatsgebuehren, sonst «vor Mandatsgebühren».
# H-340 C-H340-06: ein Quantil ist eine Schwelle -- keine Haeufigkeit
# («die Hälfte der Verläufe ...»), die bei gleichen Werten nicht stimmt.
_MEDIAN_ALS_SCHWELLE = (
    "Der Median ist der mittlere Wert, wenn man die simulierten Verläufe nach "
    "ihrer Rendite ordnet."
)
CAGR_DEFINITION_NET = (
    "Jährliche Durchschnittsrendite mit Zinseszins (CAGR) im Median der "
    "simulierten Verläufe, gerechnet ohne Ein- und Auszahlungen, nach "
    "Mandatsgebühren "
    + forecast_fee_origin_phrase(None, suffix="Kostenbasis beim Ergebnis")
    + ", vor Produktkosten (TER). " + _MEDIAN_ALS_SCHWELLE
)
CAGR_DEFINITION_GROSS = (
    "Jährliche Durchschnittsrendite mit Zinseszins (CAGR) im Median der "
    "simulierten Verläufe, gerechnet ohne Ein- und Auszahlungen, vor "
    "Mandatsgebühren (Kostenbasis beim Ergebnis) und vor Produktkosten (TER). "
    + _MEDIAN_ALS_SCHWELLE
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
        MAX_DRAWDOWN_LABEL,
        # H-311 WM-21: ausgewiesen wird der Median (mc ..._max_drawdown_p50_bps,
        # Karte «Median, simuliert»), nicht der Erwartungswert.
        # H-327 P1-5: gerechnet auf dem cashflow-neutralen Marktpfad
        # (portfolio_engine_mc_simulation, #AA-10), nicht auf dem Vermoegen.
        "Der grösste Rückgang des Werts von einem Höchststand bis zum "
        "nachfolgenden Tiefststand, in Prozent des Höchststands, gerechnet "
        "ohne Ein- und Auszahlungen. Ausgewiesen ist der Median des grössten "
        "simulierten Verlusts: der mittlere Wert, wenn man die simulierten "
        "Marktverläufe nach der Grösse ihres grössten Rückgangs ordnet.",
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
        # H-340 C-H340-06: Schwelle statt Haeufigkeit; Verlust (positive
        # Zahl) klar von der negativen Rendite getrennt.
        "Ausgewiesen ist ein Verlust in Prozent des Vermögens, als positive "
        "Zahl, zum Konfidenzniveau 95 %. Grundlage ist der 5-%-Wert (5-%-Quantil, "
        "eine Schwelle) der simulierten Renditen im ersten Jahr, ohne Ein- und "
        "Auszahlungen. Ist diese Rendite "
        "negativ, etwa −8 %, beträgt der VaR 8 %; ist sie null oder positiv, "
        "wird 0 % ausgewiesen. Wie hoch Verluste jenseits dieser Schwelle "
        "ausfallen, sagt der VaR nicht.",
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
        # H-340 C-H340-06: Perzentil als Schwelle, keine Haeufigkeit.
        "Der Fehlbetrag ist die Differenz zwischen dem Zielbetrag und dem "
        "25-%-Wert (25. Perzentil, eine Schwelle) der simulierten Werte. Er ist ein "
        "nominaler Betrag zum Zeitpunkt der Fälligkeit und nicht auf heute "
        "abgezinst; ein real definiertes Ziel ist bis zur Fälligkeit mit der "
        "Teuerung fortgeschrieben. Er ist eine Orientierungsgrösse und keine "
        "Garantie.",  # H-350 P3-6: Satzteil der frueheren zweiten Erklaerung
    ),
]


def kennzahlen_definitions(
    cost_basis_status: str | None = None, *, tail_state: str | None = None,
    fee_origin: str | None = None,
) -> list[tuple[str, str]]:
    """Glossar des Laufs. H-310c: CAGR netto nur bei ``net_of_mandate_fees``,
    sonst «vor Mandatsgebühren». H-311 WM-01: der Satz zur Verteilungsform
    passt zum gerechneten Zustand (``tail_state``). H-335 F3: die Herkunft der
    Gebuehren steht im selben Begriff wie im Investitionsansatz."""
    tail_text = tail_distribution_text(tail_state)
    net = cost_basis_status == "net_of_mandate_fees"

    def _text(label: str, text: str) -> str:
        if not net and text == CAGR_DEFINITION_NET:
            text = CAGR_DEFINITION_GROSS
        elif text == CAGR_DEFINITION_NET:
            text = text.replace(
                forecast_fee_origin_phrase(None, suffix="Kostenbasis beim Ergebnis"),
                fee_agreement_phrase(fee_origin, suffix="Kostenbasis beim Ergebnis"))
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
# pk69c (Koordinator 29.12., wie die Protokollbindung C-H355-03): «im Rahmen
# des mit Ihnen vereinbarten …auftrags», «Bestandteil des …auftrags» und «dem
# mit Ihnen abgeschlossenen Vertrag» nur, wenn fuer DIESES Mandat ein
# Vertragsabschluss belegt ist (pk69f: recommendation_release_gate.
# contract_concluded_for -- Unterschrift des KUNDEN auf dem Vertrag, im
# Dokument oder als Vor-Ort-Nachweis; ctx.contract_concluded). Sonst neutral «informiert Sie im Rahmen unserer Beratung» (nicht
# woertlich wie der Fuss «dient der Information im Rahmen der …»: PK-01, eine Quelle).
# WORTLAUT VORLAEUFIG (Owner-Liste: Pruefung durch Recht).
_DISCLAIMER_SERVICE_PRE_CONTRACT = {
    "Vermögensverwaltung": (
        "Dieses Dokument informiert Sie im Rahmen unserer Beratung. Der "
        "Teil «Ihre persönliche Anlagestrategie» beschreibt die für Sie "
        "berechnete Strategie; Bestandteil eines "
        "Vermögensverwaltungsauftrags wird er erst mit dessen Abschluss. Der "
        "Teil «Ihre persönliche Ausgangslage» gibt Ihre Angaben und unsere "
        "Einschätzung wieder."
    ),
    "Anlageberatung": (
        "Dieses Dokument informiert Sie im Rahmen unserer Beratung und "
        "enthält unsere persönliche Empfehlung. Die Anlageentscheide treffen "
        "Sie selbst; ohne Ihren Auftrag führen wir keine Transaktionen aus. "
        "Der Teil «Ihre persönliche Ausgangslage» gibt Ihre Angaben und "
        "unsere Einschätzung wieder."
    ),
    "Finanzplanung": (
        "Dieses Dokument informiert Sie im Rahmen unserer Beratung und "
        "hält Ihre Angaben, unsere Einschätzung und unsere Empfehlung fest. "
        "Ein Auftrag zur Vermögensverwaltung ist damit nicht verbunden. "
        "Enthält das Dokument persönliche Empfehlungen zu Finanzinstrumenten, "
        "gelten dafür die Pflichten der Anlageberatung."
    ),
    "Reporting only": (
        "Dieses Dokument informiert Sie im Rahmen unserer Beratung. Eine "
        "Anlageberatung oder Vermögensverwaltung erbringen wir nur, wenn sie "
        "gesondert vereinbart ist."
    ),
}
_DISCLAIMER_SERVICE_UNKNOWN_PRE_CONTRACT = (
    "Dieses Dokument informiert Sie im Rahmen unserer Beratung. Art und "
    "Umfang unserer Dienstleistung ergeben sich aus dem Vertrag, sobald er "
    "abgeschlossen ist. Der Teil «Ihre persönliche Ausgangslage» gibt Ihre "
    "Angaben und unsere Einschätzung wieder."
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
# pk69c: ohne Vertragsnachweis kein «abgeschlossener Vertrag».
_LIABILITY_CONCLUDED = (
    "Unsere Haftung richtet sich nach dem mit Ihnen abgeschlossenen Vertrag "
    "und den gesetzlichen Bestimmungen."
)
_LIABILITY_PRE_CONTRACT = (
    "Unsere Haftung richtet sich nach den gesetzlichen Bestimmungen und, "
    "sobald er abgeschlossen ist, nach dem Vertrag mit Ihnen."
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
    "Wechselkurs den Wert. Einzelne Anlagen, etwa Immobilien- oder "
    "Privatmarktanlagen, lassen sich unter Umständen nicht jederzeit zum "
    "erwarteten Preis verkaufen. Bei strukturierten Produkten tragen Sie "
    "zusätzlich das Ausfallrisiko des Emittenten. Aus vergangenen Wertentwicklungen lässt sich die "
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
        "Prospekt, Fondsvertrag bzw. Statuten und Anlagereglement, "
        "Basisinformationsblatt sowie Jahres- und Halbjahresberichte der eingesetzten kollektiven "
        "Kapitalanlagen erhalten Sie kostenlos auf Papier oder elektronisch: "
        "bei {advisor_contact}, bei der jeweiligen "
        "Fondsleitung bzw. Investmentgesellschaft mit variablem Kapital (SICAV) "
        "in der Schweiz und, für Fonds mit Sitz im Ausland, beim Vertreter in "
        "der Schweiz. Vertreter und Zahlstelle eines ausländischen Fonds sind "
        "in dessen Unterlagen genannt."
    ),
    "DE": (
        "Verkaufsprospekt, Basisinformationsblatt sowie Jahres- und "
        "Halbjahresberichte der eingesetzten Investmentfonds erhalten Sie "
        "kostenlos auf Papier oder elektronisch bei {advisor_contact} "
        "und bei der jeweiligen Verwaltungsgesellschaft."
    ),
}
_DISCLAIMER_FUND_DOCUMENTS_OTHER = (
    "Prospekt, Basisinformationsblatt sowie Jahres- und Halbjahresberichte "
    "der eingesetzten Fonds erhalten Sie kostenlos auf Papier oder "
    "elektronisch bei {advisor_contact} und bei der "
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
# PK-01 / H-327 P2-7 / H-331 N7: US-Beschraenkung fuer kollektive
# Kapitalanlagen und strukturierte Produkte -- nicht absolut (ein eigener Fonds
# kann US-tauglich sein), massgebend sind die Produktunterlagen; Einzeltitel
# tragen ihre eigenen Beschraenkungen. Wortlaut zur Pruefung durch Recht
# (Dok. 104).
_DISCLAIMER_US_PERSONS = (
    "Die aufgeführten kollektiven Kapitalanlagen und strukturierten Produkte "
    "sind in der Regel nicht für Personen bestimmt, die nach den "
    "Verkaufsbeschränkungen des jeweiligen Produkts als US-Personen gelten; "
    "massgebend sind diese Beschränkungen in den Unterlagen des jeweiligen "
    "Produkts. Wer danach als US-Person gilt, darf ein so beschränktes "
    "Produkt weder direkt noch indirekt erwerben, und es darf nicht auf "
    "solche Personen übertragen werden. Für einzelne "
    "Aktien und Anleihen gelten die Erwerbsbeschränkungen des jeweiligen "
    "Instruments."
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
_DISCLAIMER_SERVICE_BACKTEST_PRE_CONTRACT = (
    "Dieser Backtest zeigt, wie sich die Strategie mit historischen Kursen "
    "entwickelt hätte, und informiert Sie im Rahmen unserer Beratung. Art "
    "und Umfang unserer Dienstleistung ergeben sich aus dem Vertrag, sobald "
    "er abgeschlossen ist."
)
# H-331 N8: der Backtest rechnet je Anlageklasse mit einer Ersatzreihe und
# zeigt keine Produkte -- statt Fondsunterlagen und US-Absatz zu
# «aufgeführten» Produkten: Ersatzreihen, Rueckschau und der Hinweis fuer eine
# spaetere Umsetzung.
_DISCLAIMER_BACKTEST_BASIS = (
    "Der Backtest rechnet je Anlageklasse mit einer Ersatzreihe, nicht mit "
    "den Produkten einer Umsetzung. Die Gewichte sind die "
    "heute empfohlenen und werden rückwirkend angewendet; zu Beginn des "
    "Zeitraums war diese Strategie nicht bekannt."
)
_DISCLAIMER_BACKTEST_PRODUCTS = (
    "Setzen Sie die Strategie mit Produkten um, gelten deren Unterlagen und "
    "Verkaufsbeschränkungen, auch gegenüber US-Personen; die Unterlagen "
    "erhalten Sie kostenlos bei {advisor_contact}."
)
_DISCLAIMER_DOMICILE_BACKTEST = {
    "CH": _DISCLAIMER_DOMICILE["CH"],
    "DE": (
        "Dieses Dokument ist für die Kundin bzw. den Kunden dieses Mandats "
        "mit Wohnsitz in Deutschland bestimmt."
    ),
}
_DISCLAIMER_DOMICILE_BACKTEST_OTHER = (
    "Dieses Dokument ist für die Kundin bzw. den Kunden dieses Mandats "
    "bestimmt."
)
DOCUMENT_STRATEGY = "anlagestrategie"
DOCUMENT_BACKTEST = "backtest"


def disclaimer_paragraphs(
    mandate_type: str | None, jurisdiction: str | None, *, document: str = DOCUMENT_STRATEGY,
    contract_concluded: bool = False,
    strategy_agreed: bool = False,
) -> list[str]:
    """Disclaimer-Absaetze fuer Mandatstyp x Jurisdiktion (H7 C-3) und
    Dokument (H-327: der Backtest nennt keine Teile der Anlagestrategie).
    pk69c: Vertragswortlaut nur mit ``contract_concluded`` (Vertragsabschluss
    dieses Mandats belegt); Vorgabe ist die neutrale Fassung (fail-closed)."""
    service_key = normalize_disclaimer_mandate_type(mandate_type)
    advisor_contact = mandate_role_texts(mandate_type)["advisor_contact"]  # pk69i P2-A
    services = _DISCLAIMER_SERVICE if contract_concluded else _DISCLAIMER_SERVICE_PRE_CONTRACT
    service = services.get(service_key) if service_key else None
    unknown = _DISCLAIMER_SERVICE_UNKNOWN if contract_concluded else _DISCLAIMER_SERVICE_UNKNOWN_PRE_CONTRACT
    liability = _LIABILITY_CONCLUDED if contract_concluded else _LIABILITY_PRE_CONTRACT
    code = normalize_disclaimer_jurisdiction(jurisdiction)
    if document == DOCUMENT_BACKTEST:
        backtest_service = (_DISCLAIMER_SERVICE_BACKTEST if contract_concluded
                            else _DISCLAIMER_SERVICE_BACKTEST_PRE_CONTRACT)
        care_backtest = _DISCLAIMER_CARE_BACKTEST.replace(_LIABILITY_CONCLUDED, liability)
        return [
            f"{backtest_service} {care_backtest}",
            _DISCLAIMER_HISTORICAL,
            _DISCLAIMER_BACKTEST_BASIS,
            f"{_DISCLAIMER_DOMICILE_BACKTEST.get(code, _DISCLAIMER_DOMICILE_BACKTEST_OTHER)} "
            f"{_DISCLAIMER_BACKTEST_PRODUCTS.format(advisor_contact=advisor_contact)}",
        ]
    care = _DISCLAIMER_CARE.replace(_LIABILITY_CONCLUDED, liability)
    return [
        contract_wording(f"{service or unknown} {care}", contract_concluded, strategy_agreed=strategy_agreed),
        _DISCLAIMER_FORWARD_LOOKING,
        _DISCLAIMER_FUND_DOCUMENTS.get(code, _DISCLAIMER_FUND_DOCUMENTS_OTHER).format(advisor_contact=advisor_contact),
        f"{_DISCLAIMER_DOMICILE.get(code, _DISCLAIMER_DOMICILE_OTHER)} {_DISCLAIMER_US_PERSONS}",
    ]


# Neutraler CH-Standard (Mandatstyp unbekannt); Referenz im CH-Pack.
DISCLAIMER_TEXT = disclaimer_paragraphs(None, "CH")
# Zusammenfassung ohne Mandatstyp (neutrale Fassung des dritten Absatzes).
ZUSAMMENFASSUNG_TEXT = zusammenfassung_paragraphs(None)
# Neutrale Fassung (ohne Lauf: brutto, Herleitung nicht belegt).
INVESTITIONSANSATZ_TEXT = investitionsansatz_paragraphs(None)


# PK-01: eigene Zeile, ohne unbelegte Erfahrungsangabe (gilt fuer jede Firma);
# C-H355-05 (P1): neutral -- keine Aussage, dass ein Gespraech stattfand (gilt
# fuer Entwurf, neue Fassung, Archiv und Auszuege gleich).
def cover_tagline(mandate_type: str | None = None) -> str:
    """pk69i (A1182f P2-A): Gespraechsbegriff je Mandatstyp."""
    return ("Ihre Ziele, Ihr Vermögen, Ihre Strategie: nachvollziehbar berechnet, "
            f"als Grundlage für das {mandate_role_texts(mandate_type)['conversation_label']}.")


COVER_TAGLINE = cover_tagline(None)


# Neutrale Default-Berater-Kontaktdaten (Berater-Profil ueberschreibt im
# PDFContext). KEINE Marken-Eigennamen — der Berater pflegt seine eigene
# Org-Adresse in seinem Profil.
DEFAULT_ADVISOR_ORG = ""
DEFAULT_ADVISOR_STREET = ""
DEFAULT_ADVISOR_POSTAL = ""
DEFAULT_ADVISOR_PHONE = ""
DEFAULT_ADVISOR_EMAIL = ""
DEFAULT_ADVISOR_WEBSITE = ""
