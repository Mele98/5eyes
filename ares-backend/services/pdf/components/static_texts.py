"""Sprint 14: Statische Erklaerungstexte fuer Anlagestrategie-PDF.

KEINE Marken-Eigennamen von Dritt-Firmen oder externen Produkten — alle
Texte sind eigenstaendig mit neutralen Formulierungen verfasst
('wir', 'der Vermoegensverwalter',
'Sie als Kunde').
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
INVESTITIONSANSATZ_TEXT = [
    (
        "Unser Anlageansatz beruht auf dem Prinzip des zielbasierten "
        "Investierens. Gemeinsam mit Ihnen wird eine individuelle "
        "strategische Asset Allokation (iSAA) festgelegt, die in diesem "
        "Dokument unter «Ihre persönliche Anlagestrategie» dokumentiert ist. "
        "Referenzwährung ist {referenzwaehrung}. Die iSAA wurde unter "
        "Berücksichtigung Ihres Risikoprofils, Ihrer finanziellen Situation, "
        "Ihrer konkreten Ziele sowie Ihrer Präferenzen optimiert. Ziel ist es, "
        "die Wahrscheinlichkeit für die Erreichung Ihrer Lebensziele und den "
        "Zielerreichungsgrad bestmöglich auszurichten."
    ),
    (
        "Wir folgen einem klaren Prinzip der Strategietreue. Empirisch ist "
        "vielfach belegt, dass die strategische Asset Allokation den weitaus "
        "grössten Teil der langfristigen Portfoliorendite und -volatilität "
        "erklärt, während taktische Markt-Timing-Versuche und häufige "
        "Umschichtungen statistisch signifikant zu Underperformance führen. "
        "Aus diesem Grund "
        "verzichten wir bewusst auf taktische Anpassungen, prognoseabhängige "
        "Marktwetten und kurzfristige Reaktionen auf Marktbewegungen. Eine "
        "diszipliniert beibehaltene Strategie ist nach heutigem Stand der "
        "Wissenschaft der entscheidende Hebel für eine erfolgreiche "
        "Vermögensentwicklung über lange Zeiträume."
    ),
    (
        "Wir betreiben dementsprechend keine laufende Portfolio-Überwachung "
        "mit aktiver Steuerung oder Re-Balancing aus Marktgründen. Die "
        "definierte iSAA bleibt grundsätzlich bestehen, solange sich Ihre "
        "persönlichen und finanziellen Verhältnisse nicht wesentlich ändern. "
        "Eine Neujustierung der Strategie erfolgt ausschliesslich anlässlich "
        "der periodischen Aktualisierung der Eignungsprüfung — gemeinsam "
        "mit Ihnen — oder wenn Sie uns relevante Veränderungen mitteilen "
        "(z.B. Berufswechsel, Pensionierung, Erbschaft, neue Ziele, "
        "geänderter Anlagehorizont). Ein eigenmächtiges Eingreifen unseres "
        "Hauses in die Allokation findet nicht statt. Allfällige "
        "Re-Balancing-Entscheidungen liegen in Ihrer Hand bzw. werden "
        "ausdrücklich gemeinsam mit Ihnen beschlossen."
    ),
    (
        "Diese disziplinierte Vorgehensweise ist Ausdruck unserer Überzeugung, "
        "dass langfristiger Anlageerfolg weniger durch aktives Reagieren auf "
        "den Markt als vielmehr durch eine sorgfältig hergeleitete und "
        "konsequent durchgehaltene Strategie entsteht. Eine Garantie für die "
        "Zielerreichung kann auch in diesem Rahmen nicht abgegeben werden, "
        "da Anlageergebnisse von künftigen Marktentwicklungen abhängen, die "
        "ausserhalb unseres Einflussbereichs liegen."
    ),
]


ANLAGEUNIVERSUM_TITLE = "Anlageuniversum"
ANLAGEUNIVERSUM_INTRO = (
    "Zur Umsetzung der Anlagestrategie können insbesondere aktiv und "
    "passiv verwaltete Anlagefonds, Indexfonds sowie ETFs unterschiedlicher "
    "Anlageklassen, die weltweit investieren, eingesetzt werden. In Bezug "
    "auf diese Anlagefonds bestehen keine Einschränkungen, beispielsweise "
    "hinsichtlich Anlageuniversum, Domizilland, Rechtsform, Währung, "
    "Währungsabsicherung, Anlageländer, Ausschüttungspolitik, "
    "Anlagetechniken oder Anlagestrategie des Anlagefonds. Es können zudem "
    "Anlagefonds eingesetzt werden, die keinen oder mehrere nachhaltige "
    "Anlageansätze verfolgen. Folgende Arten von Anlagefonds können "
    "insbesondere eingesetzt werden (Aufzählung nicht abschliessend):"
)
ANLAGEUNIVERSUM_BULLETS = [
    "Geldmarkt-, Obligationen-, Aktien-, Immobilien-, Rohstoff-, "
    "Edelmetall-, Commodities- und Mischfonds;",
    "Dachfonds (Fund of Funds), sofern diese selbst keine Dachfonds-Produkte "
    "enthalten. Sie werden in Bezug auf Dachfonds darauf hingewiesen, dass "
    "gewisse Kosten doppelt anfallen können – einmal auf Ebene Dachfonds "
    "und einmal auf Ebene der Zielfonds;",
    "Anlagefonds, die in alternative Anlagen (z.B. Hedge Funds, Private "
    "Equity, Insurance Linked Securities) investieren, sofern sie zur "
    "Verbesserung des Risiko-/Renditeprofils des Gesamtportfolios "
    "eingesetzt werden;",
    "Derivate innerhalb der Anlagefonds (z.B. zur Absicherung von "
    "Fremdwährungs- oder Marktrisiken und/oder zu Investitionszwecken).",
]
ANLAGEUNIVERSUM_OUTRO = [
    "Zur Umsetzung der Anlagestrategien können zudem auch strukturierte "
    "Produkte (insbesondere, aber nicht ausschliesslich Zertifikate) "
    "eingesetzt werden.",
    "Daneben kann ein Teil der Vermögenswerte als Liquidität auf dem Konto "
    "gehalten werden.",
    "Die Referenzwährung ist {referenzwaehrung}. Anlagen in anderen Währungen sind "
    "zulässig, womit die Vermögenswerte Wechselkursrisiken ausgesetzt sein "
    "können.",
]


ZUSAMMENFASSUNG_TITLE = "Zusammenfassung"
ZUSAMMENFASSUNG_TEXT = [
    (
        "Dieser Bericht zeigt Ihnen die strategische Asset Allokation, die "
        "wir Ihnen empfehlen. Diese Empfehlung basiert auf Ihren Angaben zu "
        "Kenntnissen und Erfahrungen, dem Ergebnis Ihrer Eignungsprüfung "
        "bzw. dem von Ihnen gewählten Risikoprofil, Ihren Angaben zur "
        "Vermögenssituation, Ihrer voraussichtlichen Lebenserwartung, den "
        "Zielen, die Sie uns mitgeteilt haben, sowie Ihren Präferenzen."
    ),
    (
        "Sie nehmen zur Kenntnis und erklären sich damit einverstanden, dass "
        "eine exakte Umsetzung der Gewichtungen gemäss der empfohlenen "
        "strategischen Asset Allokation auf Ebene der Anlageklassen und "
        "Sub-Anlageklassen nicht möglich ist. Dies ist insbesondere darauf "
        "zurückzuführen, dass bei bestimmten Fonds nur ganze Anteile und "
        "keine Fraktionsanteile gezeichnet werden können. Daher stellen die "
        "Gewichtungen Richtwerte dar, an die wir uns im Rahmen der Umsetzung "
        "und Verwaltung des Portfolios bestmöglich annähern."
    ),
    (
        "In Bezug auf die Sub-Anlageklassen nehmen Sie zur Kenntnis und "
        "erklären sich damit einverstanden, dass wir unter Berücksichtigung "
        "Ihrer Präferenzen und der Gewichtungen der Anlageklassen im eigenen "
        "Ermessen die Gewichtungen der Sub-Anlageklassen anpassen, bestehende "
        "Sub-Anlageklassen durch andere ersetzen und auch weitere "
        "Sub-Anlageklassen einsetzen können, die nicht in der strategischen "
        "Asset Allokation aufgeführt sind."
    ),
]


# H-310c (Glossar): die CAGR-Definition folgt der Kostenbasis des Laufs --
# netto nur mit abgezogenen Mandatsgebuehren, sonst «vor Mandatsgebühren».
CAGR_DEFINITION_NET = (
    "Die durchschnittliche jährliche Wachstumsrate (CAGR) im Median-"
    "Vermögensszenario ohne Cashflows, nach Mandatsgebühren gemäss "
    "Vereinbarung (Kostenbasis beim Ergebnis), vor Produktkosten (TER). In der Hälfte der "
    "Szenarien liegt die CAGR darüber, in der anderen Hälfte darunter."
)
CAGR_DEFINITION_GROSS = (
    "Die durchschnittliche jährliche Wachstumsrate (CAGR) im Median-"
    "Vermögensszenario ohne Cashflows, vor Mandatsgebühren (Kostenbasis beim "
    "Ergebnis) und vor Produktkosten (TER). In der Hälfte der "
    "Szenarien liegt die CAGR darüber, in der anderen Hälfte darunter."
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
        "Als maximalen Drawdown bezeichnet man den grössten "
        "Verlust von einem vorigen Höchststand bis zu einem darauffolgenden "
        "Tiefstand. Dieser kann entweder historisch bestimmt werden basierend "
        "auf vergangener Performance oder vorausschauend simuliert werden. "
        "Bei einer historischen Bestimmung hängt die Kennzahl u.a. von der "
        "Länge der verfügbaren historischen Zeitserien ab. Im Fall einer "
        "vorausschauenden Simulation hängt die Kennzahl von den erwarteten "
        "zukünftigen Eigenschaften der Anlagerenditen ab. Bei den angegebenen "
        "Werten handelt es sich um vorausschauende Simulationen; "
        "ausgewiesen wird der Median des grössten simulierten Verlusts vom "
        "Höchststand (in höchstens der Hälfte der Verläufe ist der Verlust grösser).",  # C-H340-06: Quantil, keine Haeufigkeit (Bindungen)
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
        # gebunden) und vor Gebuehren (portfolio_engine_cma._expected_metrics).
        "Die durchschnittliche jährliche Wachstumsrate ohne Cashflows vor "
        "Produktkosten (TER, keine Produktauswahl gebunden) und vor Mandats- und "
        "Beratungsgebühren. Dieser "
        "Mittelwert ist ein Mass für die erwartete Rendite. "
        "Die tatsächlich realisierte jährliche Wachstumsrate kann in "
        "einzelnen Szenarien darüber oder darunter liegen.",
    ),
    (
        "VaR",
        "Der Value-at-Risk (VaR) ist eine Risikokennzahl, die angibt, welche "
        "Rendite über einen gegebenen Anlagehorizont mit einer gegebenen "
        "Wahrscheinlichkeit nicht unterschritten wird. Die angegebenen Werte "
        "wurden für einen Anlagehorizont von einem Jahr und eine "
        "Wahrscheinlichkeit von 95% simuliert (5-%-Quantil der simulierten"
        " 1-Jahres-Renditen).",
    ),
    (
        "Standardabweichung",
        "Die Standardabweichung ist eine Risikokennzahl, die angibt, wie "
        "stark die möglichen jährlichen Renditen um die erwartete Rendite "
        "schwanken. Je höher diese Kennzahl, desto stärker schwanken die "
        "möglichen Renditen um den erwarteten Wert. Sie misst nur die "
        "Schwankungsbreite: " + TAIL_TEXT_UNKNOWN,
    ),
    (
        "Zielerreichung",
        "Die Zielerreichung misst die Wahrscheinlichkeit und den "
        "Zielerreichungsgrad, mit der die angegebenen finanziellen Ziele aus "
        "heutiger Perspektive nach unserer Einschätzung erreicht werden "
        "können. Falls Ziele nicht vollumfänglich erreicht werden können, "
        "berücksichtigt diese Kennzahl ebenfalls, um wieviel das Ziel "
        "voraussichtlich verfehlt werden könnte. Die Zielerreichung wird "
        "grafisch durch Farbbalken dargestellt — je höher die "
        "Wahrscheinlichkeit, desto mehr Balken sind farbig.",
    ),
    (
        # R-00d (H-307 Q4): Etikett = core/goal_metric_contract.GOAL_SHORTFALL_LABEL;
        # der gespeicherte Wert ist nominal zur Faelligkeit, nicht auf heute abgezinst.
        "Fehlbetrag im ungünstigen Szenario (P25)",
        "Der Fehlbetrag ist die Differenz zwischen dem Zielbetrag und dem "
        "Wert, der in 75 % der simulierten Verläufe mindestens erreicht wird "
        "(25. Perzentil; höchstens ein Viertel der Verläufe liegt darunter). Er ist ein "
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
# keit/Vorsatz nichtig) und richtete sich "ausschliesslich an Personen mit
# Wohnsitz in der Schweiz", obwohl DE-Mandate moeglich sind.
# WORTLAUT VORLAEUFIG: vor dem ersten echten Mandat durch Compliance/Recht
# gegenlesen lassen (Dok. 104, Entscheid). Keine Normzitate im Kundentext.

_DISCLAIMER_SERVICE = {
    "Vermögensverwaltung": (
        "Der Baustein «Ihre persönliche Anlagestrategie» beschreibt die mit "
        "Ihnen vereinbarte Anlagestrategie und ist Bestandteil des "
        "Vermögensverwaltungsauftrags. Der Baustein «Ihre persönliche "
        "Ausgangslage» ist nicht Vertragsbestandteil; er dokumentiert Ihre "
        "Angaben sowie unsere Einschätzung."
    ),
    "Anlageberatung": (
        "Dieses Dokument enthält unsere persönliche Empfehlung im Rahmen des "
        "mit Ihnen vereinbarten Anlageberatungsauftrags. Die Anlageentscheide "
        "treffen Sie selbst; ohne Ihren Auftrag werden keine Transaktionen "
        "ausgeführt. Der Baustein «Ihre persönliche Ausgangslage» dokumentiert "
        "Ihre Angaben sowie unsere Einschätzung."
    ),
    "Finanzplanung": (
        "Dieses Dokument wurde im Rahmen des mit Ihnen vereinbarten "
        "Finanzplanungsauftrags erstellt und dokumentiert Ihre Angaben, unsere "
        "Einschätzung und unsere Empfehlung. Ein Auftrag zur "
        "Vermögensverwaltung ist damit nicht verbunden. Soweit das Dokument "
        "persönliche Empfehlungen zu Finanzinstrumenten enthält, gelten dafür "
        "die Pflichten der Anlageberatung."
    ),
    "Reporting only": (
        "Dieses Dokument wurde im Rahmen des mit Ihnen vereinbarten "
        "Reporting-Auftrags erstellt und dient Ihrer Information. Ein Auftrag "
        "zur Anlageberatung oder Vermögensverwaltung besteht nur, soweit er "
        "gesondert vereinbart ist."
    ),
}
_DISCLAIMER_SERVICE_UNKNOWN = (
    "Art und Umfang unserer Dienstleistung ergeben sich aus dem mit Ihnen "
    "abgeschlossenen Vertrag. Der Baustein «Ihre persönliche Ausgangslage» "
    "dokumentiert Ihre Angaben sowie unsere Einschätzung."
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
    "Dieses Dokument wurde mit der gebotenen Sorgfalt erstellt. Es beruht auf "
    "Ihren Angaben und auf Annahmen über künftige Marktentwicklungen. Für das "
    "Erreichen der Ziele und für künftige Wertentwicklungen wird keine "
    "Garantie übernommen. Unsere Haftung richtet sich nach dem mit Ihnen "
    "abgeschlossenen Vertrag und den gesetzlichen Bestimmungen."
)
_DISCLAIMER_FORWARD_LOOKING = (
    "Dieses Dokument enthält zukunftsgerichtete Aussagen, welche unsere "
    "Einschätzung und Erwartungen zu einem bestimmten Zeitpunkt "
    "ausdrücken. Verschiedene Risiken, Unsicherheiten und andere "
    "Einflussfaktoren können dazu führen, dass die tatsächlichen "
    "Entwicklungen und Resultate sich von unseren Erwartungen deutlich "
    "unterscheiden. Erträge und Wert von Fondsanteilen können sinken "
    "oder steigen; ein Totalverlust des angelegten Kapitals ist nicht "
    "auszuschliessen. Historische Wertentwicklungen sind keine "
    "ausreichende Basis für die Prognose zukünftiger Wert- und "
    "Preisentwicklungen."
)
_DISCLAIMER_FUND_DOCUMENTS = {
    "CH": (
        "Die regulatorischen Unterlagen der in den Portfolios enthaltenen "
        "kollektiven Kapitalanlagen (wie Prospekt, Fondsvertrag, "
        "Basisinformationsblatt und neuester Jahres- bzw. Halbjahresbericht) "
        "sind kostenlos in gedruckter oder elektronischer Form über die im "
        "Cover-Bereich angegebene Kontaktadresse erhältlich sowie bei den "
        "jeweiligen Schweizer Fondsleitungen und bei Fonds mit Sitz im "
        "Ausland bei den jeweiligen Vertretern in der Schweiz."
    ),
    "DE": (
        "Die Verkaufsunterlagen der in den Portfolios enthaltenen "
        "Investmentfonds (wie Verkaufsprospekt, Basisinformationsblatt sowie "
        "Jahres- und Halbjahresbericht) sind kostenlos in gedruckter oder "
        "elektronischer Form über die im Cover-Bereich angegebene "
        "Kontaktadresse sowie bei der jeweiligen Verwaltungsgesellschaft "
        "erhältlich."
    ),
}
_DISCLAIMER_FUND_DOCUMENTS_OTHER = (
    "Die regulatorischen Unterlagen der in den Portfolios enthaltenen "
    "Fonds (wie Prospekt, Basisinformationsblatt sowie Jahres- und "
    "Halbjahresbericht) sind kostenlos in gedruckter oder elektronischer "
    "Form über die im Cover-Bereich angegebene Kontaktadresse sowie bei der "
    "jeweiligen Fondsgesellschaft erhältlich."
)
_DISCLAIMER_DOMICILE = {
    "CH": (
        "Die in diesem Dokument enthaltenen Informationen sind für die Kundin "
        "bzw. den Kunden dieses Mandats mit Wohnsitz in der Schweiz bestimmt; "
        "rechtliche und steuerliche Hinweise beziehen sich auf die Schweiz."
    ),
    "DE": (
        "Die in diesem Dokument enthaltenen Informationen sind für die Kundin "
        "bzw. den Kunden dieses Mandats mit Wohnsitz in Deutschland bestimmt. "
        "Ob ein aufgeführtes Produkt in Deutschland vertrieben und erworben "
        "werden darf, ist vor einem Erwerb je Produkt zu prüfen."
    ),
}
_DISCLAIMER_DOMICILE_OTHER = (
    "Die in diesem Dokument enthaltenen Informationen sind für die Kundin "
    "bzw. den Kunden dieses Mandats bestimmt. Ob ein aufgeführtes Produkt im "
    "Wohnsitzstaat vertrieben und erworben werden darf, ist vor einem Erwerb "
    "je Produkt zu prüfen."
)
_DISCLAIMER_US_PERSONS = (
    "Die aufgeführten Produkte und kollektiven Kapitalanlagen dürfen weder "
    "von Personen, die gemäss US-Steuerrecht als US-Personen gelten, "
    "noch von Personen, die aus einem anderen Grund dem US-Steuerrecht "
    "unterstehen, direkt oder indirekt erworben oder auf diese "
    "übertragen werden."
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


def disclaimer_paragraphs(mandate_type: str | None, jurisdiction: str | None) -> list[str]:
    """Disclaimer-Absaetze fuer Mandatstyp x Jurisdiktion (H7 C-3)."""
    service_key = normalize_disclaimer_mandate_type(mandate_type)
    service = _DISCLAIMER_SERVICE.get(service_key) if service_key else None
    code = normalize_disclaimer_jurisdiction(jurisdiction)
    return [
        f"{service or _DISCLAIMER_SERVICE_UNKNOWN} {_DISCLAIMER_CARE}",
        _DISCLAIMER_FORWARD_LOOKING,
        _DISCLAIMER_FUND_DOCUMENTS.get(code, _DISCLAIMER_FUND_DOCUMENTS_OTHER),
        f"{_DISCLAIMER_DOMICILE.get(code, _DISCLAIMER_DOMICILE_OTHER)} {_DISCLAIMER_US_PERSONS}",
    ]


# Neutraler CH-Standard (Mandatstyp unbekannt); Referenz im CH-Pack.
DISCLAIMER_TEXT = disclaimer_paragraphs(None, "CH")


COVER_TAGLINE = (
    "Was auch immer Ihre Ziele sind: wir begleiten Sie Schritt für Schritt "
    "zu einem finanziell selbstbestimmten Leben. Individuell, persönlich und "
    "mit langjähriger Erfahrung."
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
