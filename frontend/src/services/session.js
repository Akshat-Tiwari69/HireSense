export const STAFF_SESSION_KEY = 'hiresense.staff-session.v1';
export const HIRING_REVIEW_ROLES = ['interviewer', 'recruiter', 'sector_admin'];
// Staff limited to one sector. Besides reviewing its candidates, they manage
// its job postings; the server enforces the sector on every request.
export const SECTOR_STAFF_ROLES = ['recruiter', 'sector_admin'];
export const ADMIN_ROLES = ['admin', 'super_admin'];

const STAFF_ROLES = new Set([
  'admin',
  'proctor',
  'super_admin',
  ...HIRING_REVIEW_ROLES,
]);

const LEGACY_STORAGE_KEYS = [
  'authToken',
  'userEmail',
  'userRole',
  'user_id',
  'desiredSkills',
];

const normalizeSession = (session) => {
  const token = session?.token;
  const user = session?.user;
  const role = user?.role;
  const sectorId = user?.sector_id ?? null;

  if (
    typeof token !== 'string'
    || token.trim().length === 0
    || !user
    || typeof role !== 'string'
    || !STAFF_ROLES.has(role)
    || (
      SECTOR_STAFF_ROLES.includes(role)
      && (!Number.isInteger(sectorId) || sectorId <= 0)
    )
  ) {
    throw new TypeError('A valid staff session is required');
  }

  // Both times are on this browser's clock, so a clock set wrong does not matter.
  const times = {};
  for (const key of ['renewedAt', 'expiresAt', 'endsAt']) {
    if (Number.isFinite(session[key])) times[key] = session[key];
  }

  return {
    ...times,
    token: token.trim(),
    user: {
      id: user.id ?? null,
      email: typeof user.email === 'string' ? user.email : '',
      name: typeof user.name === 'string' ? user.name : '',
      role,
      sector_id: sectorId,
    },
  };
};

// When the token and the whole session end, from the seconds the server says are left.
export const sessionTimes = (data, now = Date.now()) => (
  Number.isFinite(data?.expires_in)
    ? {
      renewedAt: now,
      expiresAt: now + data.expires_in * 1000,
      endsAt: now + (data.session_ends_in ?? data.expires_in) * 1000,
    }
    : {}
);

// The session in a login, renewal or password change answer.
export const sessionFromResponse = (response) => {
  const data = response?.data?.data;
  if (!data?.access_token || !data.user?.role) throw new Error('Invalid login response');
  return { token: data.access_token, user: data.user, ...sessionTimes(data) };
};

export const saveStaffSession = (session) => {
  const normalized = normalizeSession(session);
  window.sessionStorage.setItem(STAFF_SESSION_KEY, JSON.stringify(normalized));
  return normalized;
};

export const getStaffSession = () => {
  const serialized = window.sessionStorage.getItem(STAFF_SESSION_KEY);
  if (!serialized) return null;

  try {
    return normalizeSession(JSON.parse(serialized));
  } catch {
    window.sessionStorage.removeItem(STAFF_SESSION_KEY);
    return null;
  }
};

export const clearStaffSession = () => {
  window.sessionStorage.removeItem(STAFF_SESSION_KEY);
};

export const clearLegacyPersistentSession = () => {
  for (const key of LEGACY_STORAGE_KEYS) {
    window.localStorage.removeItem(key);
  }
};
