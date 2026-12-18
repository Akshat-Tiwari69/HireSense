import { afterEach, describe, expect, it } from 'vitest';

import {
  browserTimeZone,
  describeTimeZone,
  formatLocalDate,
  isoToLocalInputValue,
  localDateTimeToIso,
  localDayBoundsToIso,
  localInputValueToIso,
} from './datetime';

const originalTimeZone = process.env.TZ;

// Node applies a new TZ to Date and Intl as soon as it is assigned.
const useTimeZone = (zone) => {
  process.env.TZ = zone;
};

afterEach(() => {
  if (originalTimeZone === undefined) delete process.env.TZ;
  else process.env.TZ = originalTimeZone;
});

describe('scheduling from browsers in different time zones', () => {
  it.each([
    ['Asia/Kolkata', '2026-12-15T05:00:00.000Z'],
    ['America/New_York', '2026-12-15T15:30:00.000Z'],
    ['Europe/London', '2026-12-15T10:30:00.000Z'],
    ['Australia/Sydney', '2026-12-14T23:30:00.000Z'],
  ])('sends 10:30 on 15 Dec in %s as the right UTC instant', (zone, instant) => {
    useTimeZone(zone);
    expect(browserTimeZone()).toBe(zone);
    expect(localDateTimeToIso('2026-12-15', '10:30')).toBe(instant);
    expect(localInputValueToIso('2026-12-15T10:30')).toBe(instant);
  });

  it('follows summer time', () => {
    useTimeZone('Europe/London');
    expect(localDateTimeToIso('2026-07-01', '10:30')).toBe('2026-07-01T09:30:00.000Z');
  });

  it('turns missing or malformed input into null', () => {
    expect(localDateTimeToIso('', '10:30')).toBeNull();
    expect(localDateTimeToIso('2026-12-15', '')).toBeNull();
    expect(localInputValueToIso('')).toBeNull();
    expect(localInputValueToIso('tomorrow')).toBeNull();
    expect(localInputValueToIso('2026-12-15T10:30:00Z')).toBeNull();
  });
});

describe('isoToLocalInputValue', () => {
  it('shows a stored instant as local wall time', () => {
    useTimeZone('America/New_York');
    expect(isoToLocalInputValue('2026-07-16T10:00:00+00:00')).toBe('2026-07-16T06:00');
    useTimeZone('Asia/Kolkata');
    expect(isoToLocalInputValue('2026-07-16T10:00:00Z')).toBe('2026-07-16T15:30');
  });

  it('round-trips through the form', () => {
    useTimeZone('Australia/Sydney');
    const stored = '2026-12-14T23:30:00.000Z';
    expect(localInputValueToIso(isoToLocalInputValue(stored))).toBe(stored);
  });

  it('keeps empty and invalid values out of datetime-local inputs', () => {
    expect(isoToLocalInputValue(null)).toBe('');
    expect(isoToLocalInputValue('not-a-date')).toBe('');
  });
});

describe('describeTimeZone', () => {
  it('names the zone and its offset', () => {
    useTimeZone('Asia/Kolkata');
    expect(describeTimeZone(new Date('2026-12-15T05:00:00Z'))).toBe('Asia/Kolkata (GMT+5:30)');
    useTimeZone('America/New_York');
    expect(describeTimeZone(new Date('2026-12-15T05:00:00Z'))).toBe('America/New York (GMT-5)');
  });
});

describe('formatLocalDate', () => {
  it('shows the calendar day in the browser time zone', () => {
    const instant = '2026-12-14T20:00:00Z';
    useTimeZone('America/New_York');
    expect(formatLocalDate(instant)).toMatch(/\b14\b/);
    expect(formatLocalDate(instant)).not.toMatch(/\b15\b/);
    useTimeZone('Asia/Kolkata');
    expect(formatLocalDate(instant)).toMatch(/\b15\b/);
    expect(formatLocalDate(instant)).not.toMatch(/\b14\b/);
  });

  it('gives null for missing or invalid values', () => {
    expect(formatLocalDate(null)).toBeNull();
    expect(formatLocalDate('')).toBeNull();
    expect(formatLocalDate('not a date')).toBeNull();
  });
});

describe('localDayBoundsToIso', () => {
  it('gives the instants where a local day starts and ends', () => {
    useTimeZone('Asia/Kolkata');
    expect(localDayBoundsToIso('2026-12-15')).toEqual({
      start: '2026-12-14T18:30:00.000Z',
      end: '2026-12-15T18:30:00.000Z',
    });
  });

  it('keeps a day with a clock change to its real length', () => {
    useTimeZone('Europe/London');
    // The clocks go forward at 01:00 on 29 March 2026, so that day has 23 hours.
    expect(localDayBoundsToIso('2026-03-29')).toEqual({
      start: '2026-03-29T00:00:00.000Z',
      end: '2026-03-29T23:00:00.000Z',
    });
  });

  it('turns missing, malformed or impossible days into null', () => {
    expect(localDayBoundsToIso('')).toBeNull();
    expect(localDayBoundsToIso(undefined)).toBeNull();
    expect(localDayBoundsToIso('15/12/2026')).toBeNull();
    expect(localDayBoundsToIso('2026-02-30')).toBeNull();
  });
});
