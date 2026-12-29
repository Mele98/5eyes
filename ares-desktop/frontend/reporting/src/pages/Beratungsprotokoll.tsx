/**
 * U-FINMA-2.3: Sektion 16 — Beratungsprotokoll.
 *
 * Display-only. Editor + Auto-Log-Button kommen in 2.4.
 *
 * Inhalt:
 * - Übersicht-Box (aktive Einträge · letzter Termin · Tage seit)
 * - Mismatch-Banner wenn `has_active_mismatches`
 * - Retention-Warnung wenn `!retention_audit_ok`
 * - Letzter-Eintrag-Block (Typ, Datum, Channel, Topics, Risk-Warnings,
 *   Status-Pill, Integritäts-Marker)
 * - Fallback wenn kein Eintrag erfasst
 */
import { useState } from 'react';
import type { BeratungsprotokollData, BeratungsprotokollEntry } from '@/api/types';
import { ReportPage } from '@/components/ReportPage';
import { AdvisoryLogEditor } from '@/components/AdvisoryLogEditor';
import { useAdvisoryLog } from '@/api/useAdvisoryLog';
import { useUserRole } from '@/api/useUserRole';

interface BeratungsprotokollProps {
  data: BeratungsprotokollData;
  mandateId?: string;
  /** Nach erfolgreichem Save: Aggregator neu laden, damit latest_entry erscheint. */
  onReload?: () => void;
}

export function Beratungsprotokoll({
  data,
  mandateId,
  onReload,
}: BeratungsprotokollProps) {
  const { canEdit } = useUserRole();
  const { autoCreate, saving } = useAdvisoryLog(mandateId);

  const [editorOpen, setEditorOpen] = useState(false);
  const [preFilled, setPreFilled] = useState<BeratungsprotokollEntry | null>(null);

  const handleAuto = async () => {
    if (!mandateId) return;
    const entry = await autoCreate((created) => {
      // Nach Auto-Log direkt Editor öffnen, damit Berater verfeinern kann
      setPreFilled(created);
      setEditorOpen(true);
      onReload?.();
    });
    if (!entry) return;
  };

  const handleManual = () => {
    setPreFilled(null);
    setEditorOpen(true);
  };

  const handleSaved = () => {
    onReload?.();
  };

  return (
    <ReportPage
      nr={16}
      kicker="Beratungsprotokoll"
      title="Beratungsprotokoll"
      subtitle="FIDLEG-konforme Dokumentation der Beratungsgespräche, Themen und Risikohinweise."
      toolbar={
        canEdit && mandateId ? (
          <ToolbarActions
            onAuto={handleAuto}
            onManual={handleManual}
            disabled={saving}
          />
        ) : null
      }
    >
      <SummaryBox data={data} />

      {data.has_active_mismatches && data.suitability_mismatches.length > 0 ? (
        <MismatchBanner mismatches={data.suitability_mismatches} />
      ) : null}

      {!data.retention_audit_ok ? <RetentionWarning /> : null}

      {data.latest_entry ? (
        <>
          <LatestEntry entry={data.latest_entry} />
          {/* Codex-Protokollentscheid: ein Eintrag zu einem anderen Lauf oder vor
              dieser Fassung gibt die finale Fassung nicht frei -- Grund sichtbar. */}
          {data.final_report_notice ? (
            <p role="status" className="mt-section text-caption font-medium text-ink">
              {data.final_report_notice}
            </p>
          ) : null}
        </>
      ) : (
        <NoEntryHint finalNotice={data.final_report_notice} />
      )}

      {mandateId ? (
        <AdvisoryLogEditor
          open={editorOpen}
          onClose={() => setEditorOpen(false)}
          mandateId={mandateId}
          preFilled={preFilled}
          onSaved={handleSaved}
        />
      ) : null}
    </ReportPage>
  );
}

function ToolbarActions({
  onAuto,
  onManual,
  disabled,
}: {
  onAuto: () => void;
  onManual: () => void;
  disabled: boolean;
}) {
  return (
    <div className="absolute right-page-x top-block flex flex-wrap gap-2">
      <button
        type="button"
        onClick={onAuto}
        disabled={disabled}
        title="Erzeugt einen vorbefüllten Eintrag (Topics + aktuelle Suitability-Warnings)"
        className="inline-flex items-center gap-2 rounded-card border border-rule bg-canvas-panel px-3 py-1.5 text-caption text-ink-muted shadow-sm transition hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
      >
        <span aria-hidden="true">⚡</span>
        <span>Auto-Log</span>
      </button>
      <button
        type="button"
        onClick={onManual}
        disabled={disabled}
        title="Neuen Eintrag manuell anlegen"
        className="inline-flex items-center gap-2 rounded-card border border-rule bg-canvas-panel px-3 py-1.5 text-caption text-ink-muted shadow-sm transition hover:border-accent hover:text-accent disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent"
      >
        <span aria-hidden="true">＋</span>
        <span>Neuer Eintrag</span>
      </button>
    </div>
  );
}

// ---------------------------------------------------------------------------

function SummaryBox({ data }: { data: BeratungsprotokollData }) {
  const daysText =
    data.days_since_last_review === null || data.days_since_last_review === undefined
      ? '—'
      : data.days_since_last_review === 0
      ? 'heute'
      : `vor ${data.days_since_last_review} Tagen`;

  return (
    <section className="grid grid-cols-1 gap-block border-l-4 border-accent bg-canvas-subtle p-6 md:grid-cols-3">
      <SummaryCell label="Aktive Einträge" value={String(data.total_active)} />
      <SummaryCell label="Letzter Termin" value={data.last_review_date || '—'} />
      <SummaryCell label="Letzte Beratung" value={daysText} />
    </section>
  );
}

function SummaryCell({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <p className="text-micro uppercase tracking-widest text-ink-subtle">
        {label}
      </p>
      <p className="mt-2 font-serif text-h2 text-ink">{value}</p>
    </div>
  );
}

function MismatchBanner({ mismatches }: { mismatches: string[] }) {
  return (
    <section className="mt-section border-l-4 border-status-rot bg-status-rot/10 px-5 py-4">
      <p className="text-micro uppercase tracking-widest text-status-rot">
        Aktive Suitability-Hinweise
      </p>
      <ul className="mt-3 space-y-2 text-caption text-ink">
        {mismatches.map((m, idx) => (
          <li key={idx} className="flex gap-2">
            <span aria-hidden="true" className="select-none text-status-rot">
              •
            </span>
            <span>{m}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function RetentionWarning() {
  return (
    <section className="mt-section border-l-4 border-status-gelb bg-status-gelb/10 px-5 py-4">
      <p className="text-micro uppercase tracking-widest text-status-gelb">
        Aufbewahrungs-Hinweis
      </p>
      <p className="mt-2 text-caption text-ink-muted">
        Mindestens ein Beratungsprotokoll-Eintrag läuft in den nächsten
        30 Tagen ab. FIDLEG verlangt eine 10-Jahres-Aufbewahrung — bitte
        Archiv-Pflicht überprüfen.
      </p>
    </section>
  );
}

const STATUS_PALETTE: Record<string, { label: string; bg: string; text: string }> = {
  Empfohlen:           { label: 'Empfohlen',     bg: 'bg-status-neutral/15', text: 'text-status-neutral' },
  Beschlossen:         { label: 'Beschlossen',   bg: 'bg-status-gruen/15',   text: 'text-status-gruen' },
  Umgesetzt:           { label: 'Umgesetzt',     bg: 'bg-gold-subtle/40',    text: 'text-gold' },
  'Überarbeitung nötig':{ label: 'Überarbeitung', bg: 'bg-status-gelb/15',    text: 'text-status-gelb' },
  Abgelehnt:           { label: 'Abgelehnt',     bg: 'bg-status-rot/15',     text: 'text-status-rot' },
};

function StatusPill({ status }: { status: string }) {
  const p = STATUS_PALETTE[status] ?? {
    label: status || 'Unbekannt',
    bg: 'bg-status-neutral/15',
    text: 'text-status-neutral',
  };
  return (
    <span
      className={`inline-flex items-center gap-1.5 rounded-full px-2 py-0.5 text-micro font-semibold uppercase tracking-widest ${p.bg} ${p.text}`}
    >
      {p.label}
    </span>
  );
}

function LatestEntry({ entry }: { entry: BeratungsprotokollEntry }) {
  const datetime = formatSwissDateTime(entry.entry_datetime);
  const duration =
    entry.duration_minutes !== null && entry.duration_minutes !== undefined
      ? `${entry.duration_minutes} min`
      : '—';
  const channel = communicationChannelLabel(entry.communication_channel);
  const reference = shortReference(entry.integrity_hash);
  const integrityFailed = entry.integrity_verified === false;

  return (
    <section className="mt-section border border-rule">
      {integrityFailed ? (
        <div
          role="alert"
          className="border-b border-status-rot/40 bg-status-rot/10 px-5 py-3 text-caption text-status-rot"
        >
          <strong>Prüfsumme passt nicht zum Inhalt.</strong> Dieser Eintrag wurde nach dem
          Speichern verändert oder ist beschädigt. Beratungsbericht, Beratungsprotokoll und
          Beratungsentscheid können so nicht als Kunden-PDF erzeugt werden, das Kundenportal
          zeigt den Bericht nicht. Bitte den Eintrag prüfen und neu erfassen.
        </div>
      ) : null}
      <header className="flex flex-wrap items-start justify-between gap-3 border-b border-rule px-5 py-4">
        <div>
          <h2 className="font-serif text-h3 text-ink">{entry.title || '—'}</h2>
          <p className="mt-1 text-caption text-ink-muted">
            {entry.entry_type} · {datetime} · {channel} · {duration} · Version {entry.version}
          </p>
        </div>
        <StatusPill status={entry.status} />
      </header>

      {entry.description ? (
        <p className="border-b border-rule px-5 py-4 text-body text-ink">
          {entry.description}
        </p>
      ) : null}

      <dl className="grid gap-3 bg-canvas-subtle px-5 py-4 md:grid-cols-[10rem_minmax(0,1fr)]">
        {entry.topics.length > 0 ? (
          <>
            <dt className="text-micro uppercase tracking-widest text-ink-subtle">Themen</dt>
            <dd className="text-caption text-ink">{entry.topics.join(' · ')}</dd>
          </>
        ) : null}

        {entry.risk_warnings_given.length > 0 ? (
          <>
            <dt className="text-micro uppercase tracking-widest text-ink-subtle">Risiko-Hinweise</dt>
            <dd className="text-caption text-ink">
              <ul className="space-y-1">
                {entry.risk_warnings_given.map((w, idx) => (
                  <li key={idx} className="flex gap-2">
                    <span aria-hidden="true" className="select-none text-ink-subtle">
                      •
                    </span>
                    <span>{w}</span>
                  </li>
                ))}
              </ul>
            </dd>
          </>
        ) : null}

        {reference ? (
          <>
            <dt className="text-micro uppercase tracking-widest text-ink-subtle">Integrität</dt>
            <dd className="text-caption text-ink-muted">
              {/* KN9 / N-931-03: Kurzreferenz (erste 8 Zeichen, wie
                  core.customer_terms.short_reference) statt 16 Zeichen Hash.
                  Das Prüfergebnis kommt vom Backend (integrity_verified);
                  "geprüft" nur bei true, das FE rechnet selbst nichts nach. */}
              <span className="font-mono">Prüfsumme {reference}</span>{' '}
              <span className={integrityFailed ? 'font-semibold text-status-rot' : 'text-ink-subtle'}>
                {integrityStatusLabel(entry.integrity_verified)}
              </span>
            </dd>
          </>
        ) : null}
      </dl>
    </section>
  );
}

// KN9 / N-931-02: Anzeigeform wie Erfassungsformular und Kunden-PDF
// (COMMUNICATION_CHANNEL_DISPLAY); unbekannte Werte ergeben «—», nie den Rohschlüssel.
const COMMUNICATION_CHANNEL_LABELS: Record<string, string> = {
  persoenlich: 'Persönlich',
  video: 'Video',
  telefon: 'Telefon',
  schriftlich: 'Schriftlich',
  hybrid: 'Hybrid',
};

function communicationChannelLabel(value: string | null | undefined): string {
  return COMMUNICATION_CHANNEL_LABELS[String(value ?? '').trim()] ?? '—';
}

/** Gleiche Regel wie core.customer_terms.short_reference: erste 8 Zeichen; leer -> ''. */
function shortReference(value: string | null | undefined): string {
  const text = String(value ?? '').trim();
  return text ? text.slice(0, 8) : '';
}

function integrityStatusLabel(verified: boolean | null | undefined): string {
  if (verified === true) return 'verifiziert';
  if (verified === false) return 'nicht verifiziert – Eintrag verändert oder beschädigt';
  return 'nicht geprüft';
}

// H-350 A1: die Sperre der finalen Fassung kommt als Text vom Server
// (core/customer_terms.py, gleiche Regel wie PDF und Kundenportal).
function NoEntryHint({ finalNotice }: { finalNotice?: string | null }) {
  return (
    <section className="mt-section border border-rule bg-canvas-subtle px-6 py-5 text-caption italic text-ink-subtle">
      Noch kein Beratungsprotokoll für dieses Mandat erfasst. Bitte beim
      nächsten Termin einen FIDLEG-konformen Eintrag anlegen.
      {finalNotice ? (
        <p role="status" className="mt-2 not-italic font-medium text-ink">
          {finalNotice}
        </p>
      ) : null}
    </section>
  );
}

function formatSwissDateTime(iso: string | null): string {
  if (!iso) return '—';
  // ISO „2026-05-15T14:00:00.000Z" → „15.05.2026 14:00"
  try {
    const m = iso.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/);
    if (!m) return iso;
    const [, y, mo, d, hh, mm] = m;
    return `${d}.${mo}.${y} ${hh}:${mm}`;
  } catch {
    return iso;
  }
}
