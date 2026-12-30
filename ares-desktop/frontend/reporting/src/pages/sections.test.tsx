/**
 * Smoke-Tests für alle 15 Sub-App-Sektionen.
 *
 * Pro Sektion:
 * 1. Rendert ohne Crash (Schema-Drift-Schutz)
 * 2. Key-Content sichtbar (Datenpunkte aus Aggregator)
 * 3. Edge-Cases (leere Listen, fehlende Felder)
 */
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { ReportCurrencyContext } from '@/lib/reportCurrency';
import { describe, expect, it, vi } from 'vitest';
import { legacyBrandIdsIn } from '@/test/brandDigest';

vi.mock('@/api/useUserRole', () => ({
  useUserRole: () => ({
    role: 'advisor',
    canEdit: false,
    loading: false,
    error: null,
  }),
}));

vi.mock('@/api/useReportNotes', () => ({
  useReportNotes: () => ({
    state: 'ready',
    data: null,
    error: null,
    reload: () => {},
    saving: false,
    saveError: null,
    save: async () => {},
  }),
}));

// U-FINMA-2.4: useAdvisoryLog mocken, sonst macht der Editor echte POSTs
vi.mock('@/api/useAdvisoryLog', () => ({
  useAdvisoryLog: () => ({
    saving: false,
    saveError: null,
    autoCreate: vi.fn(async () => null),
    create: vi.fn(async () => null),
    reset: vi.fn(),
  }),
}));

import { Cover } from './Cover';
import { Disclaimer } from './Disclaimer';
import { Inhaltsverzeichnis } from './Inhaltsverzeichnis';
import { Ausgangslage } from './Ausgangslage';
import { Positionen } from './Positionen';
import { Pruefpunkte } from './Pruefpunkte';
import { Erkenntnisse } from './Erkenntnisse';
import { AssetAllocation } from './AssetAllocation';
import { Risikowaehrungen } from './Risikowaehrungen';
import { Branchen } from './Branchen';
import { Goals } from './Goals';
import { Risikoprofil } from './Risikoprofil';
import { BuildingBlocks } from './BuildingBlocks';
import { StatementPm } from './StatementPm';
import { WeiteresVorgehen } from './WeiteresVorgehen';
import { Beratungsprotokoll } from './Beratungsprotokoll';
import { Kostenausweis } from './Kostenausweis';
import { Eignung } from './Eignung';

import {
  makeAssetAllocation,
  makeAusgangslage,
  makeBranchen,
  makeBuildingBlocks,
  makeCostDisclosure,
  makeCover,
  makeDisclaimer,
  makeErkenntnisse,
  makeGoals,
  makeGoalsWithPaths,
  makeInhaltsverzeichnis,
  makePositionen,
  makePruefpunkte,
  makeRisikoprofil,
  makeRisikowaehrungen,
  makeStatementPm,
  makeWeiteresVorgehen,
  makeBeratungsprotokoll,
  makeSuitabilitySummary,
} from '@/test/fixtures';

// G7 N4: Bericht-Sektionen laufen in der App unter dem Mandatswaehrungs-Provider (App.tsx).
function withRouter(ui: React.ReactNode) {
  return (
    <MemoryRouter>
      <ReportCurrencyContext.Provider value="CHF">{ui}</ReportCurrencyContext.Provider>
    </MemoryRouter>
  );
}

describe('Section 1: Cover', () => {
  it('zeigt Client, Mandate, Advisor', () => {
    render(withRouter(<Cover data={makeCover()} />));
    expect(screen.getByText('Hans Muster')).toBeInTheDocument();
    expect(screen.getByText('MX-FOUNDATION-01')).toBeInTheDocument();
    expect(screen.getByText('Anna Beispiel')).toBeInTheDocument();
  });

  it('formatiert Datum im Swiss-Format DD.MM.YYYY', () => {
    render(withRouter(<Cover data={makeCover()} />));
    expect(screen.getByText('27.05.2026')).toBeInTheDocument();
  });
});

describe('Section 2: Disclaimer', () => {
  it('listet alle Hinweise', () => {
    render(withRouter(<Disclaimer data={makeDisclaimer()} />));
    expect(screen.getByText(/Beratungszwecken/)).toBeInTheDocument();
    expect(screen.getByText(/Vergangene Performance/)).toBeInTheDocument();
    expect(screen.getByText(/Monte-Carlo/)).toBeInTheDocument();
  });
});

describe('Section 3: Inhaltsverzeichnis', () => {
  it('listet Kapitel', () => {
    render(withRouter(<Inhaltsverzeichnis data={makeInhaltsverzeichnis()} />));
    expect(
      screen.queryAllByText(/Übersicht Ihrer Positionen/i).length,
    ).toBeGreaterThan(0);
  });
});

describe('Section 4: Ausgangslage', () => {
  it('rendert Client-Info mit Swiss-Format', () => {
    render(withRouter(<Ausgangslage data={makeAusgangslage()} />));
    expect(screen.getByText('49 Jahre')).toBeInTheDocument();
    expect(screen.getByText('16 Jahre')).toBeInTheDocument();
    expect(screen.getByText('Defensiv')).toBeInTheDocument();
    expect(screen.getByText('Frühpension mit 60')).toBeInTheDocument();
    expect(screen.getByText("CHF 66'000")).toBeInTheDocument();
  });

  it('rendert Wealth-Summary', () => {
    render(withRouter(<Ausgangslage data={makeAusgangslage()} />));
    expect(screen.getByText('Gesamtvermögen')).toBeInTheDocument();
    expect(screen.getByText("CHF 2'500'000")).toBeInTheDocument();
  });

  it('rendert alle 6 KPI-Karten', () => {
    render(withRouter(<Ausgangslage data={makeAusgangslage()} />));
    expect(screen.getByText('Risikobehafteter Anteil')).toBeInTheDocument();
    // H-318c P1-4: gewichtet je Ziel und Plan-Solvenz nebeneinander, nie «gesamt».
    expect(screen.getByText('Erfolgswahrscheinlichkeit je Ziel (gewichtet)')).toBeInTheDocument();
    expect(screen.getByText('Plan-Solvenz (alle Ziele gemeinsam)')).toBeInTheDocument();
    expect(screen.queryByText('Erfolgs-Wkt. gesamt')).toBeNull();
    expect(screen.getByText('Erw. Volatilität')).toBeInTheDocument();
    expect(screen.getByText('Erw. Rendite')).toBeInTheDocument();
    expect(screen.getByText('Maximaler Verlust')).toBeInTheDocument();
    expect(screen.queryByText(/Drawdown/)).toBeNull();
    expect(screen.getByText('VaR 95 %')).toBeInTheDocument();
  });

  it('rendert Alter 0 als em-dash', () => {
    const data = makeAusgangslage();
    data.client_info.alter = 0;
    render(withRouter(<Ausgangslage data={data} />));
    expect(screen.queryByText('0 Jahre')).not.toBeInTheDocument();
  });

  it('PA-04: versteckt null-Kennzahlen statt em-dash-Karten zu zeigen', () => {
    const data = makeAusgangslage();
    data.key_metrics = {
      risky_fraction_bps: 6000,
      zielerreichung_bps: null,
      exp_vol_bps: null,
      exp_return_bps: null,
      max_drawdown_bps: null,
      var_95_bps: null,
    };
    render(withRouter(<Ausgangslage data={data} />));
    expect(screen.getByText('Risikobehafteter Anteil')).toBeInTheDocument();
    // Die 5 null-Metriken werden NICHT als Karten gerendert.
    expect(screen.queryByText('Erw. Volatilität')).not.toBeInTheDocument();
    expect(screen.queryByText('VaR 95 %')).not.toBeInTheDocument();
  });

  it('MC-CONTEXT-001: zeigt Gate-Hinweis statt Kennzahlen bei blocked', () => {
    const data = makeAusgangslage();
    data.key_metrics = {
      risky_fraction_bps: null,
      zielerreichung_bps: null,
      exp_vol_bps: null,
      exp_return_bps: null,
      max_drawdown_bps: null,
      var_95_bps: null,
    };
    render(
      withRouter(
        <Ausgangslage
          data={data}
          projectionGate={{
            status: 'blocked',
            reason_code: 'no_assessment',
            projections_hidden: true,
            hinweis: 'Kein aktuelles Risikoprofil – Projektionen ausgeblendet.',
            note: null,
            hidden_channels: ['ausgangslage.key_metrics'],
            historical_ist_channels: ['ausgangslage.wealth_summary'],
          }}
        />,
      ),
    );
    expect(
      screen.getByText(/Kein aktuelles Risikoprofil – Projektionen ausgeblendet\./),
    ).toBeInTheDocument();
    expect(screen.queryByText('Risikobehafteter Anteil')).not.toBeInTheDocument();
    // IST-Vermoegensuebersicht bleibt sichtbar.
    expect(screen.getByText('Gesamtvermögen')).toBeInTheDocument();
  });

  it('PA-04: ohne Kennzahlen entfällt der ganze Kennzahlen-Block', () => {
    const data = makeAusgangslage();
    data.key_metrics = {
      risky_fraction_bps: null,
      zielerreichung_bps: null,
      exp_vol_bps: null,
      exp_return_bps: null,
      max_drawdown_bps: null,
      var_95_bps: null,
    };
    render(withRouter(<Ausgangslage data={data} />));
    expect(screen.queryByText('Kennzahlen')).not.toBeInTheDocument();
  });
});

describe('Section 5: Positionen', () => {
  it('rendert Bucket + ISIN + Swiss-Wert', () => {
    render(withRouter(<Positionen data={makePositionen()} />));
    expect(screen.getByText('Test-ETF SPI Schweiz')).toBeInTheDocument();
    expect(screen.getByText('CH0244767585')).toBeInTheDocument();
    expect(screen.getByText("CHF 300'000")).toBeInTheDocument();
  });

  it('handelt leere groups graziös', () => {
    render(
      withRouter(
        <Positionen
          data={{
            groups: [],
            total_rappen: 0,
            has_recommendation_run: false,
            hinweis: '',
          }}
        />,
      ),
    );
    expect(screen.getByText(/Keine Positionen erfasst/)).toBeInTheDocument();
  });
});

describe('Section 6: Pruefpunkte', () => {
  it('listet Bloecke', () => {
    render(withRouter(<Pruefpunkte data={makePruefpunkte()} />));
    expect(screen.getByText('Diversifikation')).toBeInTheDocument();
    expect(screen.getByText('Währungsrisiken')).toBeInTheDocument();
  });

  it('handelt leere bloecke graziös', () => {
    render(withRouter(<Pruefpunkte data={{ bloecke: [] }} />));
    expect(screen.getByText(/Keine Prüfpunkte erfasst/)).toBeInTheDocument();
  });
});

describe('Section 7: Erkenntnisse', () => {
  it('rendert alle 4 Ampel-Stati', () => {
    render(withRouter(<Erkenntnisse data={makeErkenntnisse()} />));
    expect(screen.getByText('OK')).toBeInTheDocument();
    expect(screen.getByText('Achtung')).toBeInTheDocument();
    expect(screen.getByText('Handeln')).toBeInTheDocument();
    expect(screen.getByText('Pendent')).toBeInTheDocument();
  });

  it('handelt leere checks graziös', () => {
    render(withRouter(<Erkenntnisse data={{ checks: [] }} />));
    expect(screen.getByText(/Keine Erkenntnisse erfasst/)).toBeInTheDocument();
  });
});

describe('Section 8: AssetAllocation', () => {
  it('rendert Items', () => {
    render(
      withRouter(
        <AssetAllocation
          data={makeAssetAllocation()}
          mandateId="test"
          onReload={() => {}}
        />,
      ),
    );
    expect(screen.getAllByText('Aktien').length).toBeGreaterThan(0);
    expect(screen.getAllByText('Obligationen').length).toBeGreaterThan(0);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('STALE-ALLOCATION-HIDE-TARGETS-001: veraltet -> nur Hinweis, keine Zielzahlen', () => {
    const base = makeAssetAllocation();
    const hinweis =
      'Hinweis: Soll-Allokation ist veraltet: Vermoegen, Cashflows oder Ziele haben sich seit der Berechnung geaendert. Strategie neu berechnen.';
    const { container } = render(
      withRouter(
        <AssetAllocation
          data={{
            ...base,
            items: base.items.map((it) => ({
              ...it,
              soll_bps: null,
              drift_bps: null,
              band_min_bps: null,
              band_max_bps: null,
              in_band: null,
            })),
            soll_bps: null,
            drift_bps: null,
            target_allocation_stale: true,
            soll_ausgeblendet: true,
            staleness_hinweis: hinweis,
            anmerkungen: hinweis,
          }}
          mandateId="test"
          onReload={() => {}}
        />,
      ),
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/Vermoegen, Cashflows oder Ziele/);
    expect(screen.queryByText('Aktien')).not.toBeInTheDocument();
    expect(container.textContent ?? '').not.toMatch(/SOLL \d/);
    expect(container.textContent ?? '').not.toMatch(/\d+\.\d %/);
  });
});

describe('Section 9: Risikowaehrungen', () => {
  it('rendert FX-Kategorien', () => {
    render(
      withRouter(
        <Risikowaehrungen
          data={makeRisikowaehrungen()}
          mandateId="test"
          onReload={() => {}}
        />,
      ),
    );
    expect(screen.getByText('CHF')).toBeInTheDocument();
    expect(screen.getByText('USD')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('STALE-ALLOCATION-HIDE-TARGETS-001: veraltet -> nur Hinweis, keine SOLL-Exposures', () => {
    const base = makeRisikowaehrungen();
    const hinweis =
      'Hinweis: Soll-Allokation basiert auf einem frueheren, nicht mehr aktuellen Risikoprofil. Strategie neu berechnen.';
    const { container } = render(
      withRouter(
        <Risikowaehrungen
          data={{
            ...base,
            items: base.items.map((it) => ({ ...it, ist_bps: null, soll_bps: null, drift_bps: null })),
            ist_bps: null,
            soll_bps: null,
            drift_bps: null,
            ist_basiert_auf_soll: true,
            target_allocation_stale: true,
            soll_ausgeblendet: true,
            staleness_hinweis: hinweis,
            erklaerung: hinweis,
          }}
          mandateId="test"
          onReload={() => {}}
        />,
      ),
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/Strategie neu berechnen/);
    expect(screen.queryByText('USD')).not.toBeInTheDocument();
    expect(container.textContent ?? '').not.toMatch(/\d+\.\d %/);
  });
});

describe('Section 10: Branchen', () => {
  it('rendert Sektoren', () => {
    render(
      withRouter(
        <Branchen
          data={makeBranchen()}
          mandateId="test"
          onReload={() => {}}
        />,
      ),
    );
    expect(screen.getByText('Tech')).toBeInTheDocument();
    expect(screen.getByText('Health')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('STALE-ALLOCATION-HIDE-TARGETS-001: veraltet -> nur Hinweis, keine SOLL-Exposures/Aktienquote', () => {
    const base = makeBranchen();
    const hinweis =
      'Hinweis: Soll-Allokation ist veraltet: Vermoegen, Cashflows oder Ziele haben sich seit der Berechnung geaendert. Strategie neu berechnen.';
    const { container } = render(
      withRouter(
        <Branchen
          data={{
            ...base,
            items: base.items.map((it) => ({ ...it, ist_bps: null, soll_bps: null, drift_bps: null })),
            ist_bps: null,
            soll_bps: null,
            drift_bps: null,
            anteil_aktien_bps: null,
            hinweis: null,
            ist_basiert_auf_soll: true,
            target_allocation_stale: true,
            soll_ausgeblendet: true,
            staleness_hinweis: hinweis,
            analyse: hinweis,
          }}
          mandateId="test"
          onReload={() => {}}
        />,
      ),
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/Vermoegen, Cashflows oder Ziele/);
    expect(screen.queryByText('Tech')).not.toBeInTheDocument();
    expect(container.textContent ?? '').not.toMatch(/\d+\.\d %/);
  });
});

describe('Section 11: Goals', () => {
  it('R-00d: Fehlbetrag (P25) aus dem gespeicherten Snapshot; nicht bewertet nie 0', () => {
    const data = makeGoals();
    const base = {
      metric_id: 'shortfall_p25_at_due',
      metric_label: 'Fehlbetrag im ungünstigen Szenario (P25)',
      not_evaluated_reason: null,
      currency: 'CHF',
      as_of: '2026-12-23',
      value_basis: 'nominal_at_due',
      value_basis_label: 'nominal, zum Zeitpunkt der Fälligkeit',
      target_value_mode: 'nominal',
      cost_basis: {},
      snapshot_version: 'ares-goal-shortfall/1',
    };
    data.goals = [
      { ...data.goals[0], goal_shortfall: { ...base, goal_id: 'g1', evaluation_status: 'evaluated', shortfall_p25_rappen: 12_345_67 } },
      { ...data.goals[1], goal_shortfall: { ...base, goal_id: 'g2', evaluation_status: 'not_evaluated', shortfall_p25_rappen: null, not_evaluated_reason: 'due_after_path_end' } },
      { ...data.goals[1], goal_id: 'g3', label: 'Ohne Snapshot', goal_shortfall: null },
    ];
    data.shortfall_note = 'Fehlbetrag im ungünstigen Szenario (P25): Differenz … Währung CHF, Stand 23.12.2026.';
    render(withRouter(<Goals data={data} />));
    expect(screen.getByText('Fehlbetrag im ungünstigen Szenario (P25)')).toBeInTheDocument();
    const cells = screen.getAllByTestId('goal-shortfall').map((c) => c.textContent);
    expect(cells[0]).toMatch(/CHF\s?12.346/);
    expect(cells.slice(1)).toEqual(['nicht bewertet', 'nicht verfügbar']);
    expect(cells.join(' ')).not.toMatch(/CHF\s?0\b/);
    expect(screen.getByTestId('goals-shortfall-note')).toHaveTextContent('Stand 23.12.2026');
  });

  it('rendert Goals + Achievement-Score', () => {
    render(withRouter(<Goals data={makeGoals()} />));
    expect(screen.getByText('Frühpension mit 60')).toBeInTheDocument();
    expect(screen.getByText('Haus-Umbau')).toBeInTheDocument();
    expect(screen.getByText(/7[23] %/)).toBeInTheDocument();
  });

  it('rendert Goal-Status-Pills (P5c / N-930-01: Wort vom Server, M-3)', () => {
    render(withRouter(<Goals data={makeGoals()} />));
    expect(screen.getByText('erreichbar')).toBeInTheDocument();
    expect(screen.getByText('knapp')).toBeInTheDocument();
  });

  it('P5c / N-930-01: ohne M-3-Anzeigefelder "nicht bewertbar", nie eine eigene Ampel', () => {
    const data = makeGoals();
    data.goals = [{ ...data.goals[0], status_label: undefined, status_tone: undefined, status_color: undefined }];
    render(withRouter(<Goals data={data} />));
    expect(screen.getByText('nicht bewertbar')).toBeInTheDocument();
    expect(screen.queryByText('erreichbar')).not.toBeInTheDocument();
  });

  it('zeigt MC-Hinweis-Text wenn data_pending=true', () => {
    render(withRouter(<Goals data={makeGoals()} />));
    expect(screen.getByText(/Pfade werden live berechnet/i)).toBeInTheDocument();
    // KEIN Chart bei data_pending
    expect(screen.queryByTestId('mc-paths-chart')).not.toBeInTheDocument();
  });

  it('U-12: rendert MC-Chart wenn echte Pfade vorhanden', () => {
    render(withRouter(<Goals data={makeGoalsWithPaths()} />));
    expect(screen.getByTestId('mc-paths-chart')).toBeInTheDocument();
    expect(screen.getByTestId('mc-paths-band')).toBeInTheDocument();
    expect(screen.getByTestId('mc-paths-p50')).toBeInTheDocument();
    // KEIN data_pending-Hinweis wenn echte Pfade da sind
    expect(
      screen.queryByText(/Pfade werden live berechnet/i),
    ).not.toBeInTheDocument();
  });

  it('A-9: zeigt die Steuerbasis der Pfadsimulation beim Fächer (Text vom Server)', () => {
    const data = makeGoalsWithPaths();
    const text =
      'Erfolgsquoten, Deckungsgrad, Vermögensfächer und Verzehr der Pfadsimulation verstehen sich nach der modellierten Vermögenssteuer (CH-ZH, 0.35 % p. a.).';
    data.monte_carlo_paths = { ...data.monte_carlo_paths, tax_disclosure: text };
    render(withRouter(<Goals data={data} />));
    expect(screen.getByTestId('goals-tax-disclosure')).toHaveTextContent(`Steuerbasis: ${text}`);
  });

  it('A-9: ohne Steuerbasis kein Hinweis', () => {
    render(withRouter(<Goals data={makeGoalsWithPaths()} />));
    expect(screen.queryByTestId('goals-tax-disclosure')).not.toBeInTheDocument();
  });

  it('U-12: Goal innerhalb des Horizonts hat sichtbaren Marker', () => {
    render(withRouter(<Goals data={makeGoalsWithPaths()} />));
    // Haus-Umbau: target_date 2030-01-01, time_axis 2026..2041 -> drin
    expect(screen.getByTestId('goal-marker-g2')).toBeInTheDocument();
  });

  it('GOAL-ACHIEVABILITY-ATTRIBUTION-001: Plan-Solvenz genau einmal, Spalte nach Priorität', () => {
    render(withRouter(<Goals data={makeGoals()} />));
    const kpi = screen.getByTestId('plan-solvency-kpi');
    expect(kpi).toHaveTextContent('Plan-Solvenz (alle Ziele gemeinsam)');
    expect(kpi).toHaveTextContent('46 %');
    expect(screen.getAllByText('Plan-Solvenz (alle Ziele gemeinsam)')).toHaveLength(1);
    expect(screen.getByText('Erfolgs-Wkt.')).toBeInTheDocument();
    expect(screen.getByText('Erfolgswahrscheinlichkeit je Ziel (gewichtet)')).toBeInTheDocument();
    // R-00d (CIO 24.12.): beide Kopfkennzahlen gleich gross nebeneinander, je mit Definition.
    const head = screen.getByTestId('goal-headline-kpis');
    expect(head).toContainElement(kpi);
    expect(screen.getByTestId('plan-solvency-value').className).toBe(
      screen.getByTestId('achievement-score-value').className,
    );
    expect(head).toHaveTextContent('kein Mass für den Erfolg des ganzen Plans');
    expect(head).toHaveTextContent('in denen alle Ziele gemeinsam finanziert sind');
    expect(screen.getByTestId('goals-scope-note')).toHaveTextContent(
      'Anteil der simulierten Verläufe, in denen das Ziel vollständig erreicht wird',
    );
    expect(screen.getByTestId('goals-scope-note')).toHaveTextContent('Rangfolge');
    expect(screen.queryByText('Wahrscheinlichkeit')).not.toBeInTheDocument();
  });

  it('GOAL-ACHIEVABILITY-ATTRIBUTION-001: ohne Planwert keine Plan-Solvenz-Karte', () => {
    render(withRouter(<Goals data={{ ...makeGoals(), plan_solvency: null }} />));
    expect(screen.queryByTestId('plan-solvency-kpi')).not.toBeInTheDocument();
  });

  it('GOAL-ACHIEVABILITY-ATTRIBUTION-001: Altbewertung ohne Scope trägt keine Ampel', () => {
    const data = makeGoals();
    data.goals = [{ ...data.goals[0], evaluation_scope: 'legacy_aggregate_unknown' }];
    render(withRouter(<Goals data={data} />));
    expect(screen.getByText('Altbewertung')).toBeInTheDocument();
    expect(screen.queryByText('erreichbar')).not.toBeInTheDocument();
  });

  describe('GOAL-FAILURE-DISTRIBUTION-REPORT-001: verfehlte Verläufe', () => {
    const summary = [
      {
        kind: 'liquiditaetsengpass' as const,
        label: 'Liquiditätsengpass – verfügbares Vermögen zwischen dem 7. und 9. Planjahr aufgebraucht',
        share_bps: 7000,
        first_plan_year: 7,
        last_plan_year: 9,
      },
      {
        kind: 'zielschwelle' as const,
        label: 'Zielbetrag zum Fälligkeitszeitpunkt nicht vollständig erreicht',
        share_bps: 3000,
        first_plan_year: null,
        last_plan_year: null,
      },
    ];

    it('zeigt die Verteilung kompakt je Ziel', () => {
      const data = makeGoals();
      data.goals = [{ ...data.goals[0], failure_cause_summary: summary }, data.goals[1]];
      render(withRouter(<Goals data={data} />));
      const block = screen.getByTestId('goal-failure-causes');
      expect(block).toHaveTextContent('Verfehlte Verläufe nach erstem Ereignis');
      const line = screen.getByTestId('goal-failure-causes-g1');
      expect(line).toHaveTextContent(
        'Frühpension mit 60: In den simulierten Verläufen, in denen das Ziel verfehlt wird, ' +
          'tritt zuerst ein: Liquiditätsengpass – verfügbares Vermögen zwischen dem 7. und ' +
          '9. Planjahr aufgebraucht (70 %); Zielbetrag zum Fälligkeitszeitpunkt nicht ' +
          'vollständig erreicht (30 %).',
      );
      // g2 ohne Verteilung (Altbestand) -> keine Zeile
      expect(screen.queryByTestId('goal-failure-causes-g2')).not.toBeInTheDocument();
      expect((block.textContent ?? '').toLowerCase()).not.toMatch(/weil |verursacht|aufgrund|wegen /);
    });

    it('Altbestand (Feld fehlt / null) und leere Verteilung zeigen nichts', () => {
      const data = makeGoals();
      data.goals = [
        { ...data.goals[0], failure_cause_summary: null },
        { ...data.goals[1], failure_cause_summary: [] },
      ];
      render(withRouter(<Goals data={data} />));
      expect(screen.queryByTestId('goal-failure-causes')).not.toBeInTheDocument();
      expect(screen.queryByText(/Verfehlte Verläufe/)).not.toBeInTheDocument();
    });

    it('bei veralteter/gesperrter Allokation ausgeblendet', () => {
      const data = makeGoals();
      data.goals = [{ ...data.goals[0], failure_cause_summary: summary }];
      data.target_allocation_stale = true;
      render(withRouter(<Goals data={data} />));
      expect(screen.queryByTestId('goal-failure-causes')).not.toBeInTheDocument();
    });
  });

  describe('A-7 Auflage (Codex H-291, #1050): Hinweis zur Bewertungsbasis', () => {
    const note =
      'Ausgabenziel: bewertet auf dem Beratungsvermögen, nicht auf dem Gesamtvermögen. ' +
      'Vermögen ausserhalb des Beratungsportfolios deckt diese Ausgabe in der Rechnung nicht.';

    it('zeigt den Hinweis je betroffenem Ziel', () => {
      const data = makeGoals();
      data.goals = [{ ...data.goals[0], evaluation_note: note }, { ...data.goals[1], evaluation_note: null }];
      render(withRouter(<Goals data={data} />));
      expect(screen.getByTestId('goal-evaluation-note-g1')).toHaveTextContent(`Frühpension mit 60: ${note}`);
      expect(screen.queryByTestId('goal-evaluation-note-g2')).not.toBeInTheDocument();
    });

    it('ohne Hinweis (Altbestand) nichts', () => {
      render(withRouter(<Goals data={makeGoals()} />));
      expect(screen.queryByTestId('goal-evaluation-notes')).not.toBeInTheDocument();
    });
  });

  it('U-12: Goal jenseits Horizont hat KEINEN Marker', () => {
    const data = makeGoalsWithPaths();
    // Pension (g1): target_date 2042-09-18, time_axis endet 2041 -> beyond
    render(withRouter(<Goals data={data} />));
    expect(screen.queryByTestId('goal-marker-g1')).not.toBeInTheDocument();
  });
});

describe('Section 12: Risikoprofil', () => {
  it('rendert Profil + Score', () => {
    render(withRouter(<Risikoprofil data={makeRisikoprofil()} />));
    expect(screen.getAllByText('Defensiv').length).toBeGreaterThan(0);
    expect(screen.getByText('62 / 100')).toBeInTheDocument();
    expect(screen.getByText('42.5 %')).toBeInTheDocument();
  });

  it('zeigt Override-Hinweis bei is_overridden=true', () => {
    render(withRouter(<Risikoprofil data={makeRisikoprofil()} />));
    expect(screen.getByText(/Manuelle Übersteuerung/)).toBeInTheDocument();
  });
});

describe('Section 13: BuildingBlocks', () => {
  it('rendert Blocks + Constraints', () => {
    render(withRouter(<BuildingBlocks data={makeBuildingBlocks()} />));
    expect(screen.getAllByText('Aktien').length).toBeGreaterThan(0);
    expect(screen.getByText('Maximale Risikoquote')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('zeigt Staleness-Hinweis bei veralteter Soll-Allokation', () => {
    render(
      withRouter(
        <BuildingBlocks
          data={{
            ...makeBuildingBlocks(),
            target_allocation_stale: true,
            staleness_hinweis:
              'Hinweis: Soll-Allokation ist veraltet: Vermoegen, Cashflows oder Ziele haben sich seit der Berechnung geaendert.',
          }}
        />,
      ),
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/Vermoegen, Cashflows oder Ziele/);
  });

  it('STALE-ALLOCATION-HIDE-TARGETS-001: ausgeblendete Ziele -> keine Tabelle, keine Prozente', () => {
    const base = makeBuildingBlocks();
    const { container } = render(
      withRouter(
        <BuildingBlocks
          data={{
            ...base,
            blocks: base.blocks.map((b) => ({
              ...b,
              target_bps: null,
              band_min_bps: null,
              band_max_bps: null,
            })),
            constraints: [],
            target_allocation_stale: true,
            soll_ausgeblendet: true,
            staleness_hinweis:
              'Hinweis: Soll-Allokation basiert auf einem frueheren, nicht mehr aktuellen Risikoprofil. Strategie neu berechnen.',
          }}
        />,
      ),
    );
    expect(screen.getByRole('alert')).toHaveTextContent(/Risikoprofil/);
    expect(screen.queryByText('Aktien')).not.toBeInTheDocument();
    expect(screen.queryByText('Target')).not.toBeInTheDocument();
    expect(screen.queryByText('Keine Bausteine erfasst.')).not.toBeInTheDocument();
    expect(container.querySelector('table')).toBeNull();
  });
});

describe('Section 14: StatementPm', () => {
  it('rendert Principles', () => {
    render(withRouter(<StatementPm data={makeStatementPm()} />));
    expect(screen.getByText('Langfristigkeit')).toBeInTheDocument();
    expect(screen.getByText('Diversifikation')).toBeInTheDocument();
  });
});

describe('Section 15: WeiteresVorgehen', () => {
  it('rendert Blöcke, Listen, Termin', () => {
    render(
      withRouter(
        <WeiteresVorgehen
          data={makeWeiteresVorgehen()}
          mandateId="test"
          onReload={() => {}}
        />,
      ),
    );
    expect(screen.getByText(/Quartals-Review/)).toBeInTheDocument();
    expect(screen.getByText(/Vorsorge-Aufbau/)).toBeInTheDocument();
    expect(screen.getByText(/Pillar 3a-Limit/)).toBeInTheDocument();
    expect(screen.getByText('2026-08-15')).toBeInTheDocument();
  });
});

describe('Section 16: Beratungsprotokoll (U-FINMA-2.3)', () => {
  it('rendert leeren Stand mit Hinweis', () => {
    render(withRouter(<Beratungsprotokoll data={makeBeratungsprotokoll()} mandateId="test-m" onReload={() => {}} />));
    expect(screen.getByText(/Noch kein Beratungsprotokoll/)).toBeInTheDocument();
    expect(screen.getByText(/Aktive Einträge/i)).toBeInTheDocument();
  });

  it('H-350 A1: zeigt die Sperre der finalen Fassung aus dem Server-Text', () => {
    const notice = 'Die finale Fassung des Beratungsberichts setzt ein erfasstes Beratungsprotokoll voraus.';
    render(withRouter(
      <Beratungsprotokoll data={{ ...makeBeratungsprotokoll(), final_report_notice: notice }} mandateId="test-m" onReload={() => {}} />,
    ));
    expect(screen.getByText(notice)).toBeInTheDocument();
  });

  it('H-350 A1: ohne Server-Text keine Sperrmeldung', () => {
    render(withRouter(<Beratungsprotokoll data={makeBeratungsprotokoll()} mandateId="test-m" onReload={() => {}} />));
    expect(screen.queryByText(/finale Fassung/)).not.toBeInTheDocument();
  });

  it('rendert mit aktivem Eintrag + Themen + Hash-Marker', () => {
    const data = {
      ...makeBeratungsprotokoll(),
      total_active: 3,
      last_review_date: '2026-05-15',
      days_since_last_review: 13,
      latest_entry: {
        id: 'log-1',
        entry_type: 'Jahresreview',
        title: 'Jahresreview Mai 2026',
        description: 'SAA überprüft.',
        decision: 'Strategie angepasst',
        status: 'Beschlossen',
        entry_datetime: '2026-05-15T14:00:00.000Z',
        duration_minutes: 75,
        communication_channel: 'persoenlich',
        language: 'de',
        location: 'Büro Zürich',
        participants: [],
        topics: ['SAA', 'Pensionsplanung'],
        risk_warnings_given: ['Marktrisiko'],
        cost_disclosure_given: 1,
        conflict_disclosure_ids: [],
        suitability_check_id: null,
        integrity_hash: 'a'.repeat(64),
        retain_until: '2036-05-15',
        version: 1,
        supersedes_id: null,
        superseded_by_id: null,
        last_read_at: null,
        last_read_by: null,
        created_at: '2026-05-15T14:00:00.000Z',
        updated_at: '2026-05-15T14:00:00.000Z',
      },
    };
    render(withRouter(<Beratungsprotokoll data={data} mandateId="test-m" onReload={() => {}} />));
    expect(screen.getByText('Jahresreview Mai 2026')).toBeInTheDocument();
    expect(screen.getByText('Beschlossen')).toBeInTheDocument();
    expect(screen.getByText(/SAA.*Pensionsplanung/)).toBeInTheDocument();
    expect(screen.getByText('Marktrisiko')).toBeInTheDocument();
    // KN9 / N-931-03, pk69c: kein Hash und keine «Prüfsumme»; ohne
    // integrity_verified kein "verifiziert".
    expect(screen.queryByText(/Prüfsumme/)).not.toBeInTheDocument();
    expect(screen.queryByText(/aaaaaaaa/)).not.toBeInTheDocument();
    expect(screen.getByText('nicht geprüft')).toBeInTheDocument();
    expect(screen.queryByText('verifiziert')).not.toBeInTheDocument();
    // KN9 / N-931-02: Anzeigeform statt Rohschlüssel («Persoenlich»).
    expect(screen.getByText(/· Persönlich ·/)).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('Codex-Protokollentscheid: Eintrag ohne Bindung an diese Fassung zeigt die Sperre', () => {
    const notice = 'Die finale Fassung setzt ein Beratungsprotokoll zu dieser Empfehlung voraus.';
    const base = makeBeratungsprotokoll();
    const entry = {
      id: 'log-alt', entry_type: 'Jahresreview', title: 'Älteres Gespräch', description: '', decision: null,
      status: 'Empfohlen', entry_datetime: '2020-01-06T10:00:00.000Z', duration_minutes: 30,
      communication_channel: 'persoenlich', language: 'de', location: null, participants: [], topics: [],
      risk_warnings_given: [], cost_disclosure_given: 0, conflict_disclosure_ids: [], suitability_check_id: null,
      integrity_hash: null, retain_until: null, version: 1, supersedes_id: null, superseded_by_id: null,
      last_read_at: null, last_read_by: null, created_at: '2020-01-06T10:00:00.000Z', updated_at: '2020-01-06T10:00:00.000Z',
    };
    const data = { ...base, total_active: 1, bound_entries: 0, final_report_notice: notice, latest_entry: entry };
    render(withRouter(<Beratungsprotokoll data={data} mandateId="test-m" onReload={() => {}} />));
    expect(screen.getByText('Älteres Gespräch')).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent(notice);
  });

  const kn9Entry = (overrides: Record<string, unknown>) => ({
    ...makeBeratungsprotokoll(),
    total_active: 1,
    latest_entry: {
      id: 'log-kn9', entry_type: 'Jahresreview', title: 'Jahresgespräch (fiktiv)',
      description: null, decision: null, status: 'Empfohlen',
      entry_datetime: '2026-11-20T10:00:00.000Z', duration_minutes: 45,
      communication_channel: 'persoenlich', language: 'de', location: null,
      participants: [], topics: ['Strategie'], risk_warnings_given: [],
      cost_disclosure_given: 1, conflict_disclosure_ids: [], suitability_check_id: null,
      integrity_hash: '7ad2dd92624e33ba0123456789abcdef0123456789abcdef0123456789abcdef',
      integrity_verified: true, retain_until: null, version: 1, supersedes_id: null,
      superseded_by_id: null, last_read_at: null, last_read_by: null,
      created_at: '2026-11-20T10:00:00.000Z', updated_at: '2026-11-20T10:00:00.000Z',
      ...overrides,
    },
  });

  it('KN9: verifizierter Eintrag zeigt Kurzreferenz + verifiziert, keine Warnung', () => {
    render(withRouter(<Beratungsprotokoll data={kn9Entry({})} mandateId="test-m" onReload={() => {}} />));
    expect(screen.queryByText(/Prüfsumme/)).not.toBeInTheDocument();
    expect(screen.queryByText(/7ad2dd92/)).not.toBeInTheDocument();
    expect(screen.getByText('verifiziert')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('KN9 / N-931-01: integrity_verified=false warnt beim Eintrag', () => {
    render(withRouter(<Beratungsprotokoll data={kn9Entry({ integrity_verified: false })} mandateId="test-m" onReload={() => {}} />));
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('Eintrag stimmt nicht mit dem gespeicherten Nachweis überein.');
    expect(alert).not.toHaveTextContent('Prüfsumme');
    expect(alert).toHaveTextContent('nicht als Kunden-PDF erzeugt');
    expect(screen.getByText(/nicht verifiziert – Eintrag verändert oder beschädigt/)).toBeInTheDocument();
    expect(screen.queryByText('verifiziert')).not.toBeInTheDocument();
  });

  it('KN9 / N-931-02: unbekannter Kanal zeigt «—», nie den Rohschlüssel', () => {
    render(withRouter(<Beratungsprotokoll data={kn9Entry({ communication_channel: 'vor_ort' })} mandateId="test-m" onReload={() => {}} />));
    expect(screen.queryByText(/vor_ort|Vor_ort/)).not.toBeInTheDocument();
    expect(screen.getByText(/· — ·/)).toBeInTheDocument();
  });

  it('zeigt Mismatch-Banner wenn has_active_mismatches=true', () => {
    const data = {
      ...makeBeratungsprotokoll(),
      has_active_mismatches: true,
      suitability_mismatches: [
        'Risiko-Anteil 47.0 % überschreitet Cap 45.0 % (Defensiv).',
      ],
    };
    render(withRouter(<Beratungsprotokoll data={data} mandateId="test-m" onReload={() => {}} />));
    expect(screen.getByText(/Suitability-Hinweise/i)).toBeInTheDocument();
    expect(screen.getByText(/47\.0/)).toBeInTheDocument();
  });

  it('zeigt Retention-Warnung wenn !retention_audit_ok', () => {
    const data = {
      ...makeBeratungsprotokoll(),
      retention_audit_ok: false,
    };
    render(withRouter(<Beratungsprotokoll data={data} mandateId="test-m" onReload={() => {}} />));
    expect(screen.getByText(/Aufbewahrungs-Hinweis/i)).toBeInTheDocument();
  });

  it('blendet Toolbar-Buttons ohne mandateId aus (read-only mode)', () => {
    // Wenn KEIN mandateId, soll Toolbar nicht erscheinen.
    render(withRouter(<Beratungsprotokoll data={makeBeratungsprotokoll()} />));
    expect(screen.queryByText('Auto-Log')).not.toBeInTheDocument();
    expect(screen.queryByText('Neuer Eintrag')).not.toBeInTheDocument();
  });
});

describe('Section 17: Kostenausweis (CERT-COST-PUBLICATION-001)', () => {
  it('rendert Summary-Kacheln und Kostenposten in der Mandats-Waehrung', () => {
    render(withRouter(<Kostenausweis data={makeCostDisclosure()} />));
    expect(screen.getByText("CHF 1'000'000")).toBeInTheDocument();
    expect(screen.getByText('Beratungs-/Verwaltungsgebühr')).toBeInTheDocument();
  });

  it('zeigt null rate_bps als Gedankenstrich, nie als 0.00 %', () => {
    render(withRouter(<Kostenausweis data={makeCostDisclosure()} />));
    const row = screen.getByText(/Vergütung von Dritten, einbehalten/).closest('tr');
    expect(row).not.toBeNull();
    expect(row).toHaveTextContent('—');
    expect(row).not.toHaveTextContent('0.00');
  });

  it('H-318b: Zeilen ergeben exakt die Totale (display_amounts, Erstanlage-Fall)', () => {
    // Exakt 21'600.00 + 1'749.60 + 4'871.54 = 28'221.14 -> CHF 28'221; einzeln gerundet
    // stuende 4'872 (Summe 28'222). Verteilung nach groesstem Rest aus dem Backend.
    const row = (key: string, label: string, frequency: string, amount: number) => ({
      key, label, category: 'Kosten', frequency, rate_bps: 10, amount_rappen: amount,
      basis_rappen: 270_000_000, basis_label: 'Basis', source: 'Test', is_estimate: false,
      included_in_total: true,
    });
    const data = makeCostDisclosure({
      cost_items: [
        row('fee', 'Gebühr', 'jährlich', 2_160_000),
        row('vat', 'MWST', 'jährlich', 174_960),
        row('ter', 'TER', 'jährlich', 487_154),
        row('tx', 'Transaktionskosten', 'einmalig', 308_117),
      ],
      totals: { one_time_rappen: 308_117, one_time_bps: 11, annual_rappen: 2_822_114, annual_bps: 105,
        first_year_rappen: 3_130_231, first_year_bps: 116 },
      display_amounts: { rule: 'groesster_rest_ganze_einheiten', decimals: 0,
        items: [2_160_000, 175_000, 487_100, 308_100],
        one_time_rappen: 308_100, annual_rappen: 2_822_100, first_year_rappen: 3_130_200,
        hinweis: 'Beträge auf ganze Franken so verteilt, dass sie das Total ergeben; Abweichung je Zeile unter CHF 1.' },
    });
    render(withRouter(<Kostenausweis data={data} />));
    expect(screen.getByText('TER').closest('tr')).toHaveTextContent("CHF 4'871");
    expect(screen.getByText('MWST').closest('tr')).toHaveTextContent("CHF 1'750");
    expect(screen.queryByText("CHF 4'872")).not.toBeInTheDocument();
    expect(screen.getByText("CHF 28'221")).toBeInTheDocument();
    expect(screen.getAllByText("CHF 31'302").length).toBeGreaterThan(0);
    // A318b2 P2-7: Fussnote zur Verteilung (Text aus dem Backend)
    expect(screen.getByTestId('cost-display-note')).toHaveTextContent(
      'Beträge auf ganze Franken so verteilt, dass sie das Total ergeben; Abweichung je Zeile unter CHF 1.');
  });

  it('nutzt die echte Mandats-Waehrung statt hartkodiertem CHF', () => {
    render(withRouter(<Kostenausweis data={makeCostDisclosure({ currency: 'EUR' })} />));
    expect(screen.getAllByText(/EUR /).length).toBeGreaterThan(0);
    expect(screen.queryByText(/CHF /)).not.toBeInTheDocument();
  });

  it('zeigt pending-Status statt erfundener Zahlen', () => {
    render(
      withRouter(
        <Kostenausweis
          data={makeCostDisclosure({ data_pending: true, cost_items: [], warnings: ['Noch keine Empfehlung.'] })}
        />,
      ),
    );
    expect(screen.getByText('Daten ausstehend')).toBeInTheDocument();
  });

  it('zeigt degraded-Status statt eines vollstaendigen Berichts (COST-PUBLICATION-GATE-001)', () => {
    render(
      withRouter(
        <Kostenausweis data={makeCostDisclosure({ audit_degraded: true })} />,
      ),
    );
    expect(screen.getByText('Kostenausweis nicht verfügbar')).toBeInTheDocument();
  });

  it('zeigt ungueltigen Kostennachweis als eigenen Fehler, ohne Zahlen (COST-SNAPSHOT-BINDING-001)', () => {
    render(
      withRouter(
        <Kostenausweis
          data={makeCostDisclosure({
            audit_degraded: true,
            data_pending: true,
            evidence_status: 'blocked',
            evidence_error: 'snapshot_run_mismatch',
          })}
        />,
      ),
    );
    expect(screen.getByText('Kostennachweis ungültig')).toBeInTheDocument();
    expect(screen.getByText(/snapshot_run_mismatch/)).toBeInTheDocument();
    expect(screen.queryByText('Kostenausweis nicht verfügbar')).not.toBeInTheDocument();
    expect(screen.queryByText('Anlagebasis')).not.toBeInTheDocument();
  });
});

describe('Section 17: Eignung (Suitability-Summary, U-FINMA-3)', () => {
  it('rendert ohne Crash mit passed-Check', () => {
    render(withRouter(<Eignung data={makeSuitabilitySummary()} />));
    // Header (Kicker + Titel) — beide tragen "Eignungspruefung"
    expect(screen.getAllByText(/Eignungspruefung/i).length).toBeGreaterThan(0);
    expect(screen.getByText(/Eignung gegeben/i)).toBeInTheDocument();
    expect(screen.getByText('Anna Beispiel')).toBeInTheDocument();
  });

  it('zeigt result_notes in der Beurteilung', () => {
    render(withRouter(<Eignung data={makeSuitabilitySummary()} />));
    expect(
      screen.getByText(/Anlagestrategie ist mit Risikoprofil/i),
    ).toBeInTheDocument();
  });

  it('Referenzen-Tabelle listet RiskAssessment und AdvisoryLog', () => {
    render(withRouter(<Eignung data={makeSuitabilitySummary()} />));
    const refs = screen.getByTestId('suitability-references');
    expect(refs).toHaveTextContent('Risikoprofil-Assessment');
    expect(refs).toHaveTextContent('ra-001');
    expect(refs).toHaveTextContent('Beratungsprotokoll-Eintrag');
    expect(refs).toHaveTextContent('log-1');
  });

  it('markiert verwaisten advisory_log_id Verweis', () => {
    render(
      withRouter(
        <Eignung
          data={makeSuitabilitySummary({
            linked_log_present: false,
          })}
        />,
      ),
    );
    expect(
      screen.getByText(/log-1 \(nicht gefunden\)/i),
    ).toBeInTheDocument();
  });

  it('zeigt Missing-Info-Banner bei incomplete-Check', () => {
    render(
      withRouter(
        <Eignung
          data={makeSuitabilitySummary({
            result: 'incomplete',
            missing_information: [
              'Aktualisierter Anlagehorizont fehlt',
              'Liquiditaetsbedarf nicht dokumentiert',
            ],
          })}
        />,
      ),
    );
    const banner = screen.getByTestId('suitability-missing-info');
    expect(banner).toHaveTextContent('Aktualisierter Anlagehorizont fehlt');
    expect(banner).toHaveTextContent('Liquiditaetsbedarf nicht dokumentiert');
  });

  it('zeigt FIDLEG-Art-12-Block bei Mismatch + Override', () => {
    render(
      withRouter(
        <Eignung
          data={makeSuitabilitySummary({
            result: 'mismatch',
            result_notes:
              'Kunde wuenscht offensivere Strategie als Profil zulaesst.',
            client_proceeded_despite: true,
            warning_delivered: true,
            warning_delivered_at: '2026-05-20T10:00:00.000Z',
            client_acknowledged: true,
            client_acknowledged_at: '2026-05-20T10:05:00.000Z',
          })}
        />,
      ),
    );
    const wf = screen.getByTestId('suitability-override-workflow');
    expect(wf).toHaveTextContent(/FIDLEG Art\. 12/i);
    expect(wf).toHaveTextContent(/Warnung ausgeh/i);
    expect(wf).toHaveTextContent('20.05.2026');
    expect(screen.getByText(/Mismatch dokumentiert/i)).toBeInTheDocument();
  });

  it('Empty-State wenn has_check=false', () => {
    render(
      withRouter(
        <Eignung
          data={makeSuitabilitySummary({
            has_check: false,
            check_id: null,
            performed_at: null,
            duty_type: null,
            result: null,
            result_notes: null,
            checked_by_name: '—',
            references: {
              risk_assessment_id: null,
              knowledge_assessment_id: null,
              advisory_log_id: null,
              recommendation_run_id: null,
              document_id: null,
            },
            linked_log_present: false,
          })}
        />,
      ),
    );
    const empty = screen.getByTestId('suitability-empty-state');
    expect(empty).toHaveTextContent(/Noch keine Eignungspruefung/i);
    // Summary-Box wird nicht gerendert
    expect(
      screen.queryByTestId('suitability-summary-box'),
    ).not.toBeInTheDocument();
  });
});

describe('Branding discipline', () => {
  it('keine Dritt-Marken in Cover-Defaults', () => {
    const { container } = render(withRouter(<Cover data={makeCover()} />));
    const text = container.textContent?.toLowerCase() ?? '';
    expect(text).not.toContain('swiss life');
    expect(legacyBrandIdsIn(text)).toEqual([]);
  });
});
