// The candidate privacy notice's version (#81). Applying sends it, and the
// server records it with the applicant's consent. backend/privacy_settings.py
// holds the same value, and a backend test checks that they match: change both
// whenever the notice's text in pages/LegalPage.jsx changes.
export const PRIVACY_NOTICE_VERSION = '2026-12-22';

// How long screenshots and resumes are kept, as GET /api/privacy reports them,
// in words for the notice. 0 days means the organization keeps them until it
// erases them.
export const describeRetention = (days, what, clock) => {
  if (!Number.isInteger(days) || days < 0) return null;
  if (days === 0) return `${what} are kept until the organization erases them.`;
  const period = days % 365 === 0
    ? `${days / 365} ${days === 365 ? 'year' : 'years'}`
    : `${days} ${days === 1 ? 'day' : 'days'}`;
  return `${what} are deleted ${period} after ${clock}.`;
};
