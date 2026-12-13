/**
 * CRM / Stammdaten-Editor (Track #66).
 *
 * Suche/Filter über die Client-Liste (GET /clients?search=), Trefferliste,
 * Auswahl lädt die Stammdaten in eine editierbare Form (PUT /clients/{id}).
 * Letzter Editor-Track vor dem App-Shell-Cutover (#69).
 */
import { useCallback, useEffect, useState } from 'react';
import { ApiError } from '@/api/client';
import { fetchClient, listClients, postOptHistory, updateClient } from '@/api/crm';
import {
  CLIENT_CLASSIFICATIONS,
  CLIENT_LANGUAGES,
  HOUSEHOLD_TYPES,
  SALUTATIONS,
  buildClientUpdatePayload,
  clientDisplayName,
  validateClient,
  type ClientFormInput,
} from '@/lib/clientForm';
import type {
  ClientClassification,
  ClientLanguage,
  ClientRecord,
  HouseholdType,
  Salutation,
} from '@/api/types';

type ListState = 'idle' | 'loading' | 'ready' | 'error';

function inputFromRecord(rec: ClientRecord): ClientFormInput {
  return {
    salutation: (rec.salutation as Salutation) ?? '',
    first_name: rec.first_name ?? '',
    last_name: rec.last_name ?? '',
    date_of_birth: rec.date_of_birth ?? '',
    investment_horizon_start: rec.investment_horizon_start ?? '',
    investment_horizon_end: rec.investment_horizon_end ?? '',
    country_of_residence: rec.country_of_residence ?? 'CH',
    canton: rec.canton ?? '',
    civil_status: rec.civil_status ?? '',
    profession: rec.profession ?? '',
    employer: rec.employer ?? '',
    language: (rec.language as ClientLanguage) ?? 'DE',
    household_type: (rec.household_type as HouseholdType) ?? 'Einzelperson',
    client_classification: (rec.client_classification as ClientClassification) ?? 'Privatkunde',
    is_qualified_investor: rec.is_qualified_investor === 1,
    is_professional_opt_out: rec.is_professional_opt_out === 1,
    partner_salutation: (rec.partner_salutation as Salutation) ?? '',
    partner_first_name: rec.partner_first_name ?? '',
    partner_last_name: rec.partner_last_name ?? '',
    partner_date_of_birth: rec.partner_date_of_birth ?? '',
    partner_profession: rec.partner_profession ?? '',
    notes: rec.notes ?? '',
  };
}

interface CrmEditorProps {
  /** Optional vorselektierter Kunde (Deep-Link). */
  initialClientId?: string;
}

export function CrmEditor({ initialClientId }: CrmEditorProps) {
  const [search, setSearch] = useState('');
  const [listState, setListState] = useState<ListState>('idle');
  const [results, setResults] = useState<ClientRecord[]>([]);
  const [listError, setListError] = useState('');
  const [selected, setSelected] = useState<ClientRecord | null>(null);
  const [form, setForm] = useState<ClientFormInput | null>(null);
  const [errors, setErrors] = useState<string[]>([]);
  const [statusMsg, setStatusMsg] = useState('');
  const [saving, setSaving] = useState(false);

  // DUAL-STACK-01: Klassifikation/Opt-out/Qualifizierter-Anleger sind nicht
  // mehr Teil des allgemeinen Speichern-Flows (siehe buildClientUpdatePayload).
  // Eine Aenderung laeuft ueber dieses eigene, beleggebundene Panel und
  // POST /clients/{id}/opt-history.
  const [classifying, setClassifying] = useState(false);
  const [targetClassification, setTargetClassification] = useState<ClientClassification>('Privatkunde');
  const [classificationNotes, setClassificationNotes] = useState('');
  const [classificationDocumentId, setClassificationDocumentId] = useState('');
  const [classificationSaving, setClassificationSaving] = useState(false);
  const [classificationError, setClassificationError] = useState('');

  const runSearch = useCallback(
    async (term: string, signal?: AbortSignal) => {
      setListState('loading');
      setListError('');
      try {
        const rows = await listClients({ search: term || undefined, signal });
        setResults(rows);
        setListState('ready');
      } catch (err) {
        if (err instanceof DOMException && err.name === 'AbortError') return;
        setListError(err instanceof ApiError ? err.detail : 'Kunden konnten nicht geladen werden.');
        setListState('error');
      }
    },
    [],
  );

  function selectClient(rec: ClientRecord) {
    setSelected(rec);
    setForm(inputFromRecord(rec));
    setErrors([]);
    setStatusMsg('');
    closeClassificationPanel();
  }

  function openClassificationPanel() {
    if (!selected) return;
    setTargetClassification(selected.client_classification as ClientClassification);
    setClassificationNotes('');
    setClassificationDocumentId('');
    setClassificationError('');
    setClassifying(true);
  }

  function closeClassificationPanel() {
    setClassifying(false);
    setClassificationNotes('');
    setClassificationDocumentId('');
    setClassificationError('');
  }

  async function onChangeClassification() {
    if (!selected) return;
    if (!classificationNotes.trim()) {
      setClassificationError('Begründung ist erforderlich.');
      return;
    }
    setClassificationSaving(true);
    setClassificationError('');
    try {
      await postOptHistory(selected.id, {
        // N-890-13: event_type leitet der Server aus dem Uebergang ab (FIDLEG).
        from_classification: selected.client_classification as ClientClassification,
        to_classification: targetClassification,
        client_requested: true,
        notes: classificationNotes.trim(),
        document_id: classificationDocumentId.trim() || null,
        data_classification: 'real',
      });
      const refreshed = await fetchClient(selected.id);
      setSelected(refreshed);
      setForm(inputFromRecord(refreshed));
      setResults((prev) => prev.map((r) => (r.id === refreshed.id ? refreshed : r)));
      setStatusMsg('Klassifikation geändert und gespeichert.');
      closeClassificationPanel();
    } catch (err) {
      if (err instanceof ApiError && err.status === 409) {
        setClassificationError(
          'Die Klassifikation wurde inzwischen von anderer Stelle geändert. Bitte Kundendaten neu laden und erneut versuchen.',
        );
      } else {
        setClassificationError(err instanceof ApiError ? err.detail : 'Klassifikation konnte nicht geändert werden.');
      }
    } finally {
      setClassificationSaving(false);
    }
  }

  useEffect(() => {
    const controller = new AbortController();
    void runSearch('', controller.signal);
    return () => controller.abort();
  }, [runSearch]);

  useEffect(() => {
    if (!initialClientId) return;
    const controller = new AbortController();
    fetchClient(initialClientId, { signal: controller.signal })
      .then((rec) => selectClient(rec))
      .catch(() => {
        /* Deep-Link-Fehler ist nicht fatal — Liste bleibt nutzbar. */
      });
    return () => controller.abort();
  }, [initialClientId]);

  function set<K extends keyof ClientFormInput>(field: K, value: ClientFormInput[K]) {
    setForm((prev) => (prev ? { ...prev, [field]: value } : prev));
  }

  async function onSave() {
    if (!form || !selected) return;
    const validationErrors = validateClient(form);
    if (validationErrors.length > 0) {
      setErrors(validationErrors);
      return;
    }
    setSaving(true);
    setErrors([]);
    setStatusMsg('');
    try {
      const saved = await updateClient(selected.id, buildClientUpdatePayload(form));
      setSelected(saved);
      setForm(inputFromRecord(saved));
      setResults((prev) => prev.map((r) => (r.id === saved.id ? saved : r)));
      setStatusMsg('Stammdaten gespeichert.');
    } catch (err) {
      setErrors([err instanceof ApiError ? err.detail : 'Speichern fehlgeschlagen.']);
    } finally {
      setSaving(false);
    }
  }

  const inputClass = 'mt-1 w-full rounded border border-rule bg-canvas px-2 py-1 text-body text-ink';

  return (
    <article className="mx-auto min-h-screen max-w-editorial px-page-x py-page-y">
      <header>
        <p className="text-micro uppercase tracking-widest text-ink-subtle">CRM</p>
        <h1 className="mt-block font-serif text-h1 text-ink">Kunden &amp; Stammdaten</h1>
      </header>

      <form
        role="search"
        className="mt-block flex gap-2"
        onSubmit={(e) => {
          e.preventDefault();
          void runSearch(search);
        }}
      >
        <input
          type="search"
          aria-label="Kundensuche"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Name oder Kundennummer…"
          className="flex-1 rounded border border-rule bg-canvas px-3 py-2 text-body text-ink"
        />
        <button type="submit" className="rounded bg-ink px-4 py-2 text-caption text-canvas-panel">Suchen</button>
      </form>

      <p role="status" aria-live="polite" className="mt-2 min-h-[1.25rem] text-caption text-ink-muted">
        {statusMsg}
      </p>

      <div className="mt-block grid gap-block lg:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]">
        <section aria-labelledby="results-heading">
          <h2 id="results-heading" className="text-micro uppercase tracking-widest text-ink-subtle">Treffer</h2>
          {listState === 'loading' || listState === 'idle' ? (
            <p aria-busy="true" className="mt-2 text-body text-ink-muted">Lädt…</p>
          ) : listState === 'error' ? (
            <p role="alert" className="mt-2 text-body text-status-rot">{listError}</p>
          ) : results.length === 0 ? (
            <p className="mt-2 text-body text-ink-muted">Keine Kunden gefunden.</p>
          ) : (
            <table className="mt-2 w-full border-collapse text-body" aria-label="Kunden-Trefferliste">
              <thead>
                <tr className="border-b border-rule text-left text-caption text-ink-subtle">
                  <th scope="col" className="py-2">Nr.</th>
                  <th scope="col" className="py-2">Name</th>
                  <th scope="col" className="py-2"><span className="sr-only">Aktion</span></th>
                </tr>
              </thead>
              <tbody>
                {results.map((c) => (
                  <tr key={c.id} className="border-b border-rule/50">
                    <td className="py-2">{c.client_number}</td>
                    <td className="py-2">{clientDisplayName(c)}</td>
                    <td className="py-2 text-right">
                      <button
                        type="button"
                        onClick={() => selectClient(c)}
                        className="rounded border border-rule px-2 py-1 text-caption text-ink"
                        aria-label={`Stammdaten von ${clientDisplayName(c)} bearbeiten`}
                      >
                        Öffnen
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <section aria-labelledby="form-heading">
          <h2 id="form-heading" className="text-micro uppercase tracking-widest text-ink-subtle">Stammdaten</h2>
          {!form || !selected ? (
            <p className="mt-2 text-body text-ink-muted">Einen Kunden aus der Liste wählen.</p>
          ) : (
            <>
            <form
              className="mt-2 grid grid-cols-2 gap-3"
              aria-label="Kunden-Stammdaten"
              onSubmit={(e) => {
                e.preventDefault();
                void onSave();
              }}
            >
              <label className="block text-caption text-ink-muted">
                Anrede
                <select value={form.salutation} onChange={(e) => set('salutation', e.target.value as '' | Salutation)} className={inputClass}>
                  <option value="">—</option>
                  {SALUTATIONS.map((s) => <option key={s} value={s}>{s}</option>)}
                </select>
              </label>
              <label className="block text-caption text-ink-muted">
                Sprache
                <select value={form.language} onChange={(e) => set('language', e.target.value as ClientLanguage)} className={inputClass}>
                  {CLIENT_LANGUAGES.map((l) => <option key={l} value={l}>{l}</option>)}
                </select>
              </label>
              <label className="block text-caption text-ink-muted">
                Vorname
                <input type="text" value={form.first_name} onChange={(e) => set('first_name', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Nachname
                <input type="text" value={form.last_name} onChange={(e) => set('last_name', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Geburtsdatum
                <input type="date" value={form.date_of_birth} onChange={(e) => set('date_of_birth', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Wohnsitzland
                <input type="text" value={form.country_of_residence} onChange={(e) => set('country_of_residence', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Kanton
                <input type="text" value={form.canton} onChange={(e) => set('canton', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Zivilstand
                <input type="text" value={form.civil_status} onChange={(e) => set('civil_status', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Beruf
                <input type="text" value={form.profession} onChange={(e) => set('profession', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Arbeitgeber
                <input type="text" value={form.employer} onChange={(e) => set('employer', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Haushaltstyp
                <select value={form.household_type} onChange={(e) => set('household_type', e.target.value as HouseholdType)} className={inputClass}>
                  {HOUSEHOLD_TYPES.map((h) => <option key={h} value={h}>{h}</option>)}
                </select>
              </label>
              <label className="block text-caption text-ink-muted">
                Anlagehorizont ab
                <input type="date" value={form.investment_horizon_start} onChange={(e) => set('investment_horizon_start', e.target.value)} className={inputClass} />
              </label>
              <label className="block text-caption text-ink-muted">
                Anlagehorizont bis
                <input type="date" value={form.investment_horizon_end} onChange={(e) => set('investment_horizon_end', e.target.value)} className={inputClass} />
              </label>

              {form.household_type !== 'Einzelperson' && (
                <fieldset className="col-span-2 mt-2 grid grid-cols-2 gap-3 rounded border border-rule p-3">
                  <legend className="px-1 text-micro uppercase tracking-widest text-ink-subtle">Partner</legend>
                  <label className="block text-caption text-ink-muted">
                    Anrede
                    <select value={form.partner_salutation} onChange={(e) => set('partner_salutation', e.target.value as '' | Salutation)} className={inputClass}>
                      <option value="">—</option>
                      {SALUTATIONS.map((s) => <option key={s} value={s}>{s}</option>)}
                    </select>
                  </label>
                  <label className="block text-caption text-ink-muted">
                    Geburtsdatum
                    <input type="date" value={form.partner_date_of_birth} onChange={(e) => set('partner_date_of_birth', e.target.value)} className={inputClass} />
                  </label>
                  <label className="block text-caption text-ink-muted">
                    Vorname
                    <input type="text" value={form.partner_first_name} onChange={(e) => set('partner_first_name', e.target.value)} className={inputClass} />
                  </label>
                  <label className="block text-caption text-ink-muted">
                    Nachname
                    <input type="text" value={form.partner_last_name} onChange={(e) => set('partner_last_name', e.target.value)} className={inputClass} />
                  </label>
                  <label className="col-span-2 block text-caption text-ink-muted">
                    Beruf
                    <input type="text" value={form.partner_profession} onChange={(e) => set('partner_profession', e.target.value)} className={inputClass} />
                  </label>
                </fieldset>
              )}

              <label className="col-span-2 block text-caption text-ink-muted">
                Notizen
                <textarea value={form.notes} onChange={(e) => set('notes', e.target.value)} rows={2} className={inputClass} />
              </label>

              {errors.length > 0 && (
                <ul role="alert" aria-live="assertive" className="col-span-2 list-disc rounded border border-status-rot/40 bg-status-rot/5 p-3 pl-8 text-caption text-status-rot">
                  {errors.map((msg, idx) => <li key={idx}>{msg}</li>)}
                </ul>
              )}

              <div className="col-span-2 flex justify-end">
                <button type="submit" disabled={saving} className="rounded bg-ink px-4 py-2 text-caption text-canvas-panel disabled:opacity-50">
                  {saving ? 'Wird gespeichert…' : 'Stammdaten speichern'}
                </button>
              </div>
            </form>

            <div className="mt-4 rounded border border-rule p-3" aria-labelledby="classification-heading">
              <p id="classification-heading" className="text-micro uppercase tracking-widest text-ink-subtle">
                Klassifikation (FIDLEG)
              </p>
              <p className="mt-2 text-body text-ink">
                Klassifikation: <strong>{form.client_classification}</strong>
              </p>
              <ul className="mt-1 flex flex-wrap gap-4 text-caption text-ink-muted">
                <li aria-label={`Qualifizierter Anleger: ${form.is_qualified_investor ? 'ja' : 'nein'}`}>
                  {form.is_qualified_investor ? '✓' : '✕'} Qualifizierter Anleger
                </li>
                <li aria-label={`Professional Opt-out: ${form.is_professional_opt_out ? 'ja' : 'nein'}`}>
                  {form.is_professional_opt_out ? '✓' : '✕'} Professional Opt-out
                </li>
              </ul>
              <p className="mt-2 text-caption text-ink-subtle">
                Diese Felder sind nicht Teil des allgemeinen Speichern-Vorgangs. Eine Änderung der
                Klassifikation ist nur beleggebunden über die Funktion unten möglich.
              </p>
              {!classifying && (
                <button
                  type="button"
                  onClick={openClassificationPanel}
                  className="mt-3 rounded border border-rule px-3 py-1 text-caption text-ink"
                >
                  Klassifikation ändern
                </button>
              )}

              {classifying && (
                <form
                  aria-label="Klassifikation ändern"
                  className="mt-3 grid gap-3"
                  onSubmit={(e) => {
                    e.preventDefault();
                    void onChangeClassification();
                  }}
                >
                  <label className="block text-caption text-ink-muted">
                    Neue Klassifikation
                    <select
                      value={targetClassification}
                      onChange={(e) => setTargetClassification(e.target.value as ClientClassification)}
                      className={inputClass}
                    >
                      {CLIENT_CLASSIFICATIONS.map((c) => <option key={c} value={c}>{c}</option>)}
                    </select>
                  </label>
                  <label className="block text-caption text-ink-muted">
                    Begründung
                    <textarea
                      value={classificationNotes}
                      onChange={(e) => setClassificationNotes(e.target.value)}
                      rows={2}
                      className={inputClass}
                    />
                  </label>
                  <label className="block text-caption text-ink-muted">
                    Beleg-/Dokument-Referenz (optional)
                    <input
                      type="text"
                      value={classificationDocumentId}
                      onChange={(e) => setClassificationDocumentId(e.target.value)}
                      className={inputClass}
                    />
                  </label>

                  {classificationError && (
                    <p role="alert" className="text-caption text-status-rot">{classificationError}</p>
                  )}

                  <div className="flex justify-end gap-2">
                    <button
                      type="button"
                      onClick={closeClassificationPanel}
                      className="rounded border border-rule px-3 py-1 text-caption text-ink"
                    >
                      Abbrechen
                    </button>
                    <button
                      type="submit"
                      disabled={classificationSaving}
                      className="rounded bg-ink px-4 py-2 text-caption text-canvas-panel disabled:opacity-50"
                    >
                      {classificationSaving ? 'Wird gespeichert…' : 'Klassifikation speichern'}
                    </button>
                  </div>
                </form>
              )}
            </div>
            </>
          )}
        </section>
      </div>
    </article>
  );
}
