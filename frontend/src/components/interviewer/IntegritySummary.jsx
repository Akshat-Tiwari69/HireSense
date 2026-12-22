import { useState } from 'react';
import { ShieldAlert } from 'lucide-react';

import EvidenceImage from '../proctoring/EvidenceImage';
import { Button } from '../ui/button';
import { formatLocalDateTime } from '../../lib/datetime';
import {
  SEVERITY_LABELS,
  SEVERITY_LEVELS,
  SEVERITY_STYLES,
  VERDICTS,
  describeEventCount,
  formatEventType,
  minutesIntoSession,
  mostSevereEvents,
} from '../../lib/integrity';
import { cn } from '../../lib/utils';

// Enough to see what matters at a glance; the rest is one click away.
const COLLAPSED_EVENTS = 8;

const Pill = ({ className, children }) => (
  <span className={cn('inline-flex shrink-0 items-center rounded-full border px-2.5 py-0.5 text-xs font-medium', className)}>
    {children}
  </span>
);

const VerdictCard = ({ verdict, proctorAssigned }) => {
  const known = verdict && VERDICTS[verdict.verdict];
  return (
    <div className="rounded-xl border border-slate-200 p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-xs font-medium uppercase tracking-[0.12em] text-slate-600">Proctor verdict</p>
        {known ? <Pill className={known.className}>{known.label}</Pill> : null}
      </div>
      {known ? (
        <>
          <p className="mt-3 whitespace-pre-line break-words text-sm leading-6 text-slate-700">
            {verdict.notes || known.description}
          </p>
          <p className="mt-3 text-xs text-slate-600">
            {verdict.proctor_name || 'A former proctor'}
            {verdict.recorded_at ? `, ${formatLocalDateTime(verdict.recorded_at, { withYear: true })}` : ''}
          </p>
        </>
      ) : (
        <p className="mt-3 text-sm leading-6 text-slate-600">
          {proctorAssigned
            ? 'The proctor has not recorded a verdict yet.'
            : 'No proctor was assigned to this session, so there is no verdict.'}
        </p>
      )}
    </div>
  );
};

const EventCounts = ({ integrity }) => {
  const total = integrity.events_total || 0;
  return (
    <div className="rounded-xl border border-slate-200 p-5">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <p className="text-xs font-medium uppercase tracking-[0.12em] text-slate-600">Recorded events</p>
        <p className="text-sm font-semibold tabular-nums text-slate-950">{describeEventCount(total)}</p>
      </div>
      {total ? (
        <>
          <dl className="mt-3 grid grid-cols-4 gap-2" aria-label="Events by severity">
            {SEVERITY_LEVELS.map((level) => {
              const value = integrity.by_severity?.[level] || 0;
              return (
                <div
                  key={level}
                  className={cn(
                    'rounded-lg border px-1 py-1.5 text-center',
                    value ? SEVERITY_STYLES[level] : 'border-slate-200 text-slate-400',
                  )}
                >
                  <dt className="text-[11px] font-medium">{SEVERITY_LABELS[level]}</dt>
                  <dd className="text-base font-semibold tabular-nums">{value}</dd>
                </div>
              );
            })}
          </dl>
          <ul className="mt-4 space-y-1.5 text-sm text-slate-700" aria-label="Events by type">
            {(integrity.by_type || []).map((entry) => (
              <li key={entry.type} className="flex items-baseline justify-between gap-3">
                <span className="min-w-0 break-words">{formatEventType(entry.type)}</span>
                <span className="shrink-0 tabular-nums text-slate-600">{entry.count}</span>
              </li>
            ))}
          </ul>
        </>
      ) : (
        <p className="mt-3 text-sm leading-6 text-slate-600">No integrity events were recorded during this assessment.</p>
      )}
      <p className="mt-4 text-xs leading-5 text-slate-600">
        These signals come from the candidate&apos;s browser and can be wrong. Weigh them as evidence; they never change the scores.
      </p>
    </div>
  );
};

const Timeline = ({ events, total, startedAt }) => {
  const [expanded, setExpanded] = useState(false);
  const shown = expanded ? events : mostSevereEvents(events, COLLAPSED_EVENTS);
  const hiddenCount = events.length - shown.length;
  let note = null;
  if (hiddenCount > 0) note = `Showing the ${shown.length} most severe of ${total} events, in order.`;
  else if (total > events.length) note = `Showing the ${events.length} most severe of ${total} events, in order.`;

  return (
    <div className="mt-5">
      <div className="mb-3 flex flex-wrap items-baseline justify-between gap-2">
        <h4 className="text-sm font-semibold text-slate-950">Timeline</h4>
        {note ? <p className="text-xs text-slate-600">{note}</p> : null}
      </div>
      <ol className="divide-y divide-slate-100 rounded-xl border border-slate-200" aria-label="Integrity events in order">
        {shown.map((event) => {
          const severity = SEVERITY_STYLES[event.severity] ? event.severity : 'medium';
          const minutes = minutesIntoSession(event.timestamp, startedAt);
          return (
            <li key={event.id} className="flex flex-col gap-3 p-4 sm:flex-row sm:items-start">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <Pill className={SEVERITY_STYLES[severity]}>{SEVERITY_LABELS[severity]}</Pill>
                  <p className="text-sm font-medium text-slate-950">{formatEventType(event.type)}</p>
                </div>
                {event.description ? (
                  <p className="mt-1.5 break-words text-sm leading-6 text-slate-600">{event.description}</p>
                ) : null}
                <p className="mt-1 text-xs text-slate-600">
                  <time dateTime={event.timestamp}>{formatLocalDateTime(event.timestamp)}</time>
                  {minutes === null ? '' : `, ${minutes ? `${minutes} min into the session` : 'in the first minute'}`}
                </p>
              </div>
              {event.screenshot_url ? (
                <div className="shrink-0">
                  <EvidenceImage screenshotUrl={event.screenshot_url} />
                </div>
              ) : null}
            </li>
          );
        })}
      </ol>
      {hiddenCount > 0 ? (
        <Button type="button" variant="outline" size="sm" className="mt-3" onClick={() => setExpanded(true)}>
          Show all {events.length} events
        </Button>
      ) : null}
    </div>
  );
};

// What was flagged during the session and the proctor's verdict, for the
// reviewer to weigh before deciding (#66).
const IntegritySummary = ({ integrity, startedAt, proctored = true }) => {
  if (!integrity) return null;
  const events = Array.isArray(integrity.events) ? integrity.events : [];
  return (
    <section aria-labelledby="integrity-heading">
      <div className="mb-4 flex items-center gap-2">
        <ShieldAlert className="h-4 w-4 text-slate-600" aria-hidden="true" />
        <h3 id="integrity-heading" className="text-sm font-semibold text-slate-950">
          Integrity
        </h3>
      </div>
      {proctored ? null : (
        <p className="mb-4 rounded-lg border border-amber-200 bg-amber-50 px-4 py-3 text-sm text-amber-900">
          Proctoring was off for this role, so nothing was monitored during this session.
        </p>
      )}
      <div className="grid gap-5 lg:grid-cols-[1.1fr_1fr]">
        <VerdictCard verdict={integrity.verdict} proctorAssigned={integrity.proctor_assigned} />
        <EventCounts integrity={integrity} />
      </div>
      {events.length ? <Timeline events={events} total={integrity.events_total || events.length} startedAt={startedAt} /> : null}
    </section>
  );
};

export default IntegritySummary;
