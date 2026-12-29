# Backtest-Benchmark: Standard, freie Wahl, Governance

Stand: 21.12.2026 (H-292 BT-09, Entscheid D3; ergänzt nach Codex-Audit H-294). Gilt für den Strategie-Backtest in App, JSON (`GET /mandates/{id}/backtest/strategy`) und PDF (`backtest.pdf`); der Kontext ist in allen drei Kanälen derselbe (`benchmark_context`, H-292 BT-04).

## Umgesetzt

| Fall | Kennzeichnung (`benchmark_context`) | Verhalten |
|---|---|---|
| Kein Benchmark gewählt | `kind=house_matrix_reference`, `approval=house_matrix_reference`, Label «Referenz der Hausmatrix (‹Profil›): …» | Referenzzeile der Hausmatrix der Policy, mit der die Soll-Allokation erzeugt wurde, für das aktuelle Risikoprofil. Herkunft im Kontext (`reference`: Policy, Policy-Version, Score-Band, Profil). |
| Referenz nicht auflösbar | `kind=none` | Kein Ersatz-Benchmark. Hinweis «Kein Standard-Benchmark: …» mit Reason-Code aus `services/house_matrix_benchmark.py`. |
| Frei gewählter Mix (Anlageklassen oder Sub-Anlageklassen) | `kind=free_mix` bzw. `free_sub_asset_mix`, `approval=exploratory`, Label «Explorativer Vergleich – frei gewählt, nicht freigegeben: …» | Bleibt möglich, ersetzt aber nie die verbindliche Referenz (H-294): sie steht daneben in `binding_reference` mit Hinweis «Explorativer Vergleich; verbindliche Referenz bleibt die Hausmatrix-Version …». Passungsprüfung: weicht der Aktienanteil des Benchmarks um mehr als 20 Prozentpunkte von der Strategie ab, erscheint ein Hinweis in App und PDF (`suitability_warning`). |
| Depotcheck | `kind=house_matrix_reference` | Der Depotcheck-Vergleich nutzt schon die gebundene Hausmatrix-Referenz. Verbindlich nur mit datierter Version derselben Zeile (H-294). |
| Referenz deckt Nutzung, Währung oder datierte Version nicht (H-294) | `approval=exploratory`, Label «Explorativer Vergleich – Hausmatrix-Referenz nicht bestätigt: …», Grund in `binding_note` | Verbindlich ist die Referenz nur, wenn die Policy-Version am Stichtag gilt (`valid_from` ≤ Stichtag < `valid_to`), die Nutzung `strategy_backtest_benchmark` ist und die Währung der Mandatswährung bzw. der gemeldeten Ergebniswährung (`return_currency`) entspricht. Die Referenz trägt `use`, `currency`, `policy_version`, `valid_from`, `valid_to`, `as_of`. |

Code: `services/backtest_strategy.py` (`benchmark_context_with_governance`, `SUITABILITY_EQUITY_GAP_BPS = 2000`, `run_strategy_backtest(benchmark_reference, benchmark_note)`), `services/house_matrix_benchmark.py::resolve_house_matrix_reference`; die Routen `/backtest/strategy` und `backtest.pdf` setzen den Standard.

## Nach dem Release (dokumentiert, nicht gebaut)

- **Eigene Benchmark-Freigabe:** ein Benchmark je Risikoprofil und Referenzwährung als eigenes, versioniertes Objekt. Freigabe im Vier-Augen-Prinzip (Anlagekomitee). Der Backtest bindet die freigegebene Version (Identität und Hash) wie die Hausmatrix-Lineage.
- **Selbstbezug:** die Strategie wird aus derselben Hausmatrix-Zeile abgeleitet. Der Vergleich mit dieser Zeile ist deshalb weitgehend selbstbezüglich. Ein unabhängiger, investierbarer Benchmark je Profil löst das. Owner-Entscheid offen (H-292 Abschnitt 4.3).
- **Freie Mischungen im Kunden-PDF:** Ob frei gewählte Vergleiche im Kunden-PDF überhaupt zulässig sind oder nur intern, entscheidet Compliance. Bis dahin sind sie als «explorativ, nicht freigegeben» gekennzeichnet und werden auf Passung geprüft.
- **Schwelle der Passungsprüfung** (20 Prozentpunkte Aktienanteil): Hauswert, durch Owner/Compliance zu bestätigen.
