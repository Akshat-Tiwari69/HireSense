import { describe, expect, it } from 'vitest';

import {
  describeEventCount,
  formatEventType,
  integrityWarning,
  minutesIntoSession,
  mostSevereEvents,
  verdictInfo,
} from './integrity';

const integrity = (overrides = {}) => ({
  events_total: 0,
  by_severity: { critical: 0, high: 0, medium: 0, low: 0 },
  proctor_assigned: true,
  verdict: null,
  ...overrides,
});

describe('formatEventType', () => {
  it('names the signals the assessment page reports, including face and clipboard checks', () => {
    expect(formatEventType('tab_hidden')).toBe('Assessment tab hidden');
    expect(formatEventType('multiple_faces')).toBe('More than one face');
    expect(formatEventType('copy_paste')).toBe('Copy, cut or paste');
    expect(formatEventType('focus_lost')).toBe('Window lost focus');
  });

  it('shows any other event by its own name', () => {
    expect(formatEventType('phone-detected_twice')).toBe('Phone detected twice');
    expect(formatEventType('constructor')).toBe('Constructor');
    expect(formatEventType('')).toBe('Integrity event');
    expect(formatEventType(undefined)).toBe('Integrity event');
  });
});

describe('integrityWarning', () => {
  it('stays quiet when nothing severe happened and the proctor raised nothing', () => {
    expect(integrityWarning(null)).toBeNull();
    expect(integrityWarning(integrity({ by_severity: { critical: 0, high: 0, medium: 3, low: 2 } }))).toBeNull();
    expect(integrityWarning(integrity({ verdict: { verdict: 'clear' } }))).toBeNull();
  });

  it('warns about high-severity events and says the score ignores them', () => {
    expect(integrityWarning(integrity({ by_severity: { critical: 1, high: 1, medium: 0, low: 0 } }))).toBe(
      '2 high-severity integrity events were recorded. The proctor has not recorded a verdict yet. '
        + 'This recommendation comes from the scores alone and does not account for integrity.',
    );
  });

  it("includes the proctor's verdict, even a clear one", () => {
    expect(integrityWarning(integrity({
      by_severity: { critical: 0, high: 1, medium: 0, low: 0 },
      verdict: { verdict: 'clear' },
    }))).toBe(
      '1 high-severity integrity event was recorded. The proctor marked the session clear. '
        + 'This recommendation comes from the scores alone and does not account for integrity.',
    );
  });

  it('warns when the proctor flagged the session without any severe event', () => {
    expect(integrityWarning(integrity({ verdict: { verdict: 'integrity_concern' }, proctor_assigned: false })))
      .toBe('The proctor raised an integrity concern. '
        + 'This recommendation comes from the scores alone and does not account for integrity.');
  });

  it('does not mention a missing verdict when no proctor watched', () => {
    expect(integrityWarning(integrity({
      by_severity: { critical: 0, high: 1, medium: 0, low: 0 },
      proctor_assigned: false,
    }))).not.toMatch(/verdict/);
  });
});

describe('timeline helpers', () => {
  it('counts minutes into the session', () => {
    expect(minutesIntoSession('2026-12-15T10:14:59Z', '2026-12-15T10:00:00Z')).toBe(14);
    expect(minutesIntoSession('2026-12-15T09:59:00Z', '2026-12-15T10:00:00Z')).toBe(0);
    expect(minutesIntoSession('2026-12-15T10:14:59Z', null)).toBeNull();
  });

  it('keeps the most severe events, earliest first on ties, in their original order', () => {
    const events = [
      { id: 1, severity: 'low' },
      { id: 2, severity: 'high' },
      { id: 3, severity: 'medium' },
      { id: 4, severity: 'low' },
      { id: 5, severity: 'critical' },
      { id: 6, severity: 'medium' },
    ];

    expect(mostSevereEvents(events, 3).map((event) => event.id)).toEqual([2, 3, 5]);
    expect(mostSevereEvents(events, 4).map((event) => event.id)).toEqual([2, 3, 5, 6]);
    expect(mostSevereEvents(events, 10)).toBe(events);
  });

  it('describes counts and verdicts', () => {
    expect(describeEventCount(0)).toBe('No events');
    expect(describeEventCount(1)).toBe('1 event');
    expect(describeEventCount(12)).toBe('12 events');
    expect(verdictInfo('review_needed').label).toBe('Review needed');
    expect(verdictInfo('constructor')).toBeNull();
    expect(verdictInfo(null)).toBeNull();
  });
});
