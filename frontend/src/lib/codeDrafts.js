// Unsaved code is kept on the candidate's device while they work, so a reload,
// a closed tab or a browser crash does not lose it. The server keeps a copy for
// other devices (hooks/useCodeDraftSync.js). Drafts are never scored: only
// "Save solution" (or submitting) sends code for that.

export const MAX_CODE_LENGTH = 100_000;

const PREFIX = 'hiresense:code-draft:';
const MAX_AGE_MS = 24 * 60 * 60 * 1000;

const storage = () => {
  try {
    return window.localStorage;
  } catch {
    return null;
  }
};

// A short fingerprint of the saved solution a draft continues from. A draft
// whose saved solution has since changed (saved from another device) is stale.
export const solutionFingerprint = (solution) => {
  if (!solution) return null;
  const text = `${solution.language}\n${solution.code}`;
  let hash = 0x811c9dc5;
  for (let index = 0; index < text.length; index += 1) {
    hash ^= text.charCodeAt(index);
    hash = Math.imul(hash, 0x01000193);
  }
  return `${text.length}:${(hash >>> 0).toString(36)}`;
};

const draftKey = (assessmentId) => `${PREFIX}${assessmentId}`;

export const clearCodeDraft = (assessmentId) => {
  try {
    storage()?.removeItem(draftKey(assessmentId));
  } catch {
    // Storage can be unavailable (privacy modes); drafts are best effort.
  }
};

export const saveCodeDraft = (assessmentId, { language, codes, savedSolution }, now = Date.now()) => {
  const store = storage();
  if (!store || !assessmentId) return;
  try {
    // One assessment at a time: drafts from earlier assessments are dropped.
    for (let index = store.length - 1; index >= 0; index -= 1) {
      const key = store.key(index);
      if (key?.startsWith(PREFIX) && key !== draftKey(assessmentId)) store.removeItem(key);
    }
    store.setItem(draftKey(assessmentId), JSON.stringify({
      language,
      codes,
      base: solutionFingerprint(savedSolution),
      savedAt: now,
    }));
  } catch {
    // A full or unavailable storage only means no draft for this change.
  }
};

const isValidDraft = (draft) => (
  draft
  && typeof draft === 'object'
  && typeof draft.language === 'string'
  && Number.isFinite(draft.savedAt)
  && draft.codes
  && typeof draft.codes === 'object'
  && Object.values(draft.codes).every(
    (code) => typeof code === 'string' && code.length <= MAX_CODE_LENGTH,
  )
);

// The draft for this assessment, or null when there is none, it is older than
// a day, or the saved solution changed since it was written.
export const loadCodeDraft = (assessmentId, savedSolution, now = Date.now()) => {
  const store = storage();
  if (!store || !assessmentId) return null;
  let draft = null;
  try {
    draft = JSON.parse(store.getItem(draftKey(assessmentId)) || 'null');
  } catch {
    draft = null;
  }
  if (
    !isValidDraft(draft)
    || now - draft.savedAt > MAX_AGE_MS
    || draft.base !== solutionFingerprint(savedSolution)
  ) {
    clearCodeDraft(assessmentId);
    return null;
  }
  return { language: draft.language, codes: { ...draft.codes }, savedAt: draft.savedAt };
};

// A draft reaches the server a moment after it was typed, so a copy on this
// device that seems this much older can still be the newer one.
const SENDING_MS = 5_000;

// The code to go on with: the newer of this device's draft and the server's
// (newest first), completed with languages only the other one has. The server
// says how old its drafts are, so a wrong clock on the device does not matter.
export const mergeCodeDrafts = (device, server, now = Date.now()) => {
  const serverCodes = Object.fromEntries((server || []).map(({ language, code }) => [language, code]));
  const newest = server?.[0];
  if (!newest) return device;
  if (!device) return { language: newest.language, codes: serverCodes };
  return now - device.savedAt <= newest.age_seconds * 1000 + SENDING_MS
    ? { language: device.language, codes: { ...serverCodes, ...device.codes } }
    : { language: newest.language, codes: { ...device.codes, ...serverCodes } };
};
