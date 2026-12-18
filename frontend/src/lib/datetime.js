// Date and time inputs show the browser's local time; the API takes and returns
// ISO 8601 instants with an offset. These helpers convert between the two.

const pad = (value) => String(value).padStart(2, '0');

const validDate = (value) => {
  if (value === null || value === undefined || value === '') return null;
  const date = value instanceof Date ? value : new Date(value);
  return Number.isNaN(date.getTime()) ? null : date;
};

// A local date ("2026-12-15") and time ("10:30") as an ISO 8601 UTC instant.
export const localDateTimeToIso = (date, time) => (
  date && time ? localInputValueToIso(`${date}T${time}`) : null
);

// A datetime-local input value ("2026-12-15T10:30") as an ISO 8601 UTC instant.
// A date-time string without an offset is local time to the browser.
export const localInputValueToIso = (value) => {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2})?$/.test(value || '')) return null;
  return validDate(value)?.toISOString() ?? null;
};

// An API instant as a datetime-local input value in the browser's time zone.
export const isoToLocalInputValue = (value) => {
  const date = validDate(value);
  if (!date) return '';
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`
    + `T${pad(date.getHours())}:${pad(date.getMinutes())}`;
};

// Older names that some browsers still report, by their current IANA name.
const RENAMED_TIME_ZONES = {
  'Asia/Calcutta': 'Asia/Kolkata',
  'Asia/Katmandu': 'Asia/Kathmandu',
  'Asia/Rangoon': 'Asia/Yangon',
  'Asia/Saigon': 'Asia/Ho_Chi_Minh',
  'Europe/Kiev': 'Europe/Kyiv',
};

// The browser's IANA time zone, such as "Europe/London", when it reports one.
export const browserTimeZone = () => {
  try {
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || null;
    return RENAMED_TIME_ZONES[zone] || zone;
  } catch {
    return null;
  }
};

const offsetLabel = (date) => {
  try {
    return new Intl.DateTimeFormat('en-US', { timeZoneName: 'shortOffset' })
      .formatToParts(date)
      .find((part) => part.type === 'timeZoneName')?.value || '';
  } catch {
    return '';
  }
};

// The browser's time zone for people, such as "Asia/Kolkata (GMT+5:30)".
export const describeTimeZone = (at = new Date()) => {
  const zone = browserTimeZone();
  const offset = offsetLabel(validDate(at) || new Date());
  if (zone && offset) return `${zone.replaceAll('_', ' ')} (${offset})`;
  return zone ? zone.replaceAll('_', ' ') : offset || 'your local time zone';
};

// An instant in the browser's time zone, with the zone named, such as
// "Tue, 15 Dec, 10:30 AM GMT+5:30".
export const formatLocalDateTime = (value, { withYear = false } = {}) => {
  const date = validDate(value);
  if (!date) return null;
  return date.toLocaleString([], {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
    ...(withYear ? { year: 'numeric' } : {}),
    hour: 'numeric',
    minute: '2-digit',
    timeZoneName: 'short',
  });
};

// The calendar day of an instant in the browser's time zone, such as
// "14 Dec 2026".
export const formatLocalDate = (value) => {
  const date = validDate(value);
  if (!date) return null;
  return date.toLocaleDateString([], { day: 'numeric', month: 'short', year: 'numeric' });
};

// A local calendar day ("2026-12-15") as the instants, in ISO 8601 UTC, where
// it starts and where the next day starts. The next day is counted on the
// calendar, because a day with a clock change is not 24 hours long.
export const localDayBoundsToIso = (day) => {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day || '');
  if (!match) return null;
  const [year, month, date] = match.slice(1).map(Number);
  const start = new Date(year, month - 1, date);
  if (start.getMonth() !== month - 1 || start.getDate() !== date) return null;
  const end = new Date(year, month - 1, date + 1);
  return { start: start.toISOString(), end: end.toISOString() };
};
