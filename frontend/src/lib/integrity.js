// Integrity events and proctor verdicts, worded for the people who act on them (#66).

// Signals the assessment page reports, including the face, clipboard and focus
// checks. Anything else is shown by its own name.
const EVENT_LABELS = new Map([
  ['tab_hidden', 'Assessment tab hidden'],
  ['tab_switch', 'Switched tabs'],
  ['focus_lost', 'Window lost focus'],
  ['copy_paste', 'Copy, cut or paste'],
  ['camera_interrupted', 'Camera interrupted'],
  ['no_face', 'No face visible'],
  ['multiple_faces', 'More than one face'],
  ['unknown_person', 'Unrecognized person'],
  ['face_detection_unavailable', 'Face checks unavailable'],
]);

export const formatEventType = (type) => {
  if (EVENT_LABELS.has(type)) return EVENT_LABELS.get(type);
  const words = String(type ?? '').replace(/[_-]+/g, ' ').trim();
  return words ? words[0].toUpperCase() + words.slice(1) : 'Integrity event';
};

export const SEVERITY_LEVELS = ['critical', 'high', 'medium', 'low'];

export const SEVERITY_LABELS = {
  critical: 'Critical',
  high: 'High',
  medium: 'Medium',
  low: 'Low',
};

export const SEVERITY_STYLES = {
  critical: 'border-red-300 bg-red-100 text-red-800',
  high: 'border-red-200 bg-red-50 text-red-700',
  medium: 'border-amber-200 bg-amber-50 text-amber-800',
  low: 'border-slate-200 bg-slate-50 text-slate-700',
};

export const VERDICT_OPTIONS = ['clear', 'review_needed', 'integrity_concern'];

export const VERDICTS = {
  clear: {
    label: 'Clear',
    description: 'Nothing in the session needs follow-up.',
    className: 'border-emerald-200 bg-emerald-50 text-emerald-800',
  },
  review_needed: {
    label: 'Review needed',
    description: 'Something should be looked at before deciding.',
    className: 'border-amber-200 bg-amber-50 text-amber-900',
  },
  integrity_concern: {
    label: 'Integrity concern',
    description: 'The session may not have been taken fairly.',
    className: 'border-red-200 bg-red-50 text-red-800',
  },
};

// The hiring reviewer needs to know why a session needs a second look.
export const NOTES_REQUIRED = new Set(['review_needed', 'integrity_concern']);
export const MAX_VERDICT_NOTES = 2000;

const VERDICT_SENTENCES = {
  clear: 'The proctor marked the session clear.',
  review_needed: 'The proctor marked the session for review.',
  integrity_concern: 'The proctor raised an integrity concern.',
};

const count = (value, one, many) => `${value} ${value === 1 ? one : many}`;

export const describeEventCount = (total) => (
  total ? count(total, 'event', 'events') : 'No events'
);

/**
 * The warning shown beside the automated recommendation, or null. The
 * recommendation is computed from scores alone, and integrity never changes a
 * score, so the reviewer is told when there is more to weigh.
 */
export const integrityWarning = (integrity) => {
  if (!integrity) return null;
  const severe = (integrity.by_severity?.critical || 0) + (integrity.by_severity?.high || 0);
  const verdict = VERDICT_OPTIONS.includes(integrity.verdict?.verdict) ? integrity.verdict.verdict : null;
  if (!severe && verdict !== 'review_needed' && verdict !== 'integrity_concern') return null;

  const parts = [];
  if (severe) {
    parts.push(`${count(severe, 'high-severity integrity event was', 'high-severity integrity events were')} recorded.`);
  }
  if (verdict) parts.push(VERDICT_SENTENCES[verdict]);
  else if (integrity.proctor_assigned) parts.push('The proctor has not recorded a verdict yet.');
  parts.push('This recommendation comes from the scores alone and does not account for integrity.');
  return parts.join(' ');
};

/** Minutes into the session, for the timeline ("At 14 min"), or null. */
export const minutesIntoSession = (timestamp, startedAt) => {
  const at = Date.parse(timestamp);
  const start = Date.parse(startedAt);
  if (Number.isNaN(at) || Number.isNaN(start)) return null;
  return Math.max(0, Math.floor((at - start) / 60000));
};

const SEVERITY_RANK = { critical: 4, high: 3, medium: 2, low: 1 };

/** The ``limit`` most severe events (earliest first on ties), kept in their order. */
export const mostSevereEvents = (events, limit) => {
  if (events.length <= limit) return events;
  const kept = new Set(
    events
      .map((event, index) => ({ event, index }))
      .sort((a, b) => (
        (SEVERITY_RANK[b.event.severity] || 0) - (SEVERITY_RANK[a.event.severity] || 0)
        || a.index - b.index
      ))
      .slice(0, limit)
      .map(({ event }) => event),
  );
  return events.filter((event) => kept.has(event));
};

/** The label and style of a stored verdict, or null for none or an unknown one. */
export const verdictInfo = (verdict) => (VERDICT_OPTIONS.includes(verdict) ? VERDICTS[verdict] : null);
