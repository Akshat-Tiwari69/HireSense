/**
 * Decision logic for the face, clipboard and focus checks (#54), kept free of
 * MediaPipe and of the page so it can be unit tested. The page and hooks feed
 * it observations; it decides when one is worth a proctor's attention.
 */

export const FACE_SAMPLE_INTERVAL_MS = 1000;

// A condition must persist this long before it is reported, so a candidate
// glancing down or a detector miss on one frame does not create an event.
const FACE_CONDITION_THRESHOLD_MS = {
  no_face: 5000,
  multiple_faces: 3000,
};

// After an event is reported, the same type is not reported again until the
// candidate has been back in a normal state and this much time has passed.
const FACE_REPORT_COOLDOWN_MS = 30000;

const FACE_EVENTS = {
  no_face: {
    severity: 'high',
    description: 'No face was visible on camera for several seconds.',
  },
  multiple_faces: {
    severity: 'high',
    description: 'More than one face was visible on camera.',
  },
};

// In dim light the detector finds the real face with less confidence, and sees
// faces in shadows or boxes one face twice. One weak detection is enough to say
// that the candidate is there, but another face must be clear and separate.
export const FACE_MIN_CONFIDENCE = 0.4;
const EXTRA_FACE_MIN_CONFIDENCE = 0.7;
const EXTRA_FACE_MAX_OVERLAP = 0.3;

const overlapShare = (a, b) => {
  const width = Math.min(a.originX + a.width, b.originX + b.width) - Math.max(a.originX, b.originX);
  const height = Math.min(a.originY + a.height, b.originY + b.height) - Math.max(a.originY, b.originY);
  if (width <= 0 || height <= 0) return 0;
  return (width * height) / Math.min(a.width * a.height, b.width * b.height);
};

/** How many faces the detections of one frame stand for. */
export const countFaces = (detections = []) => {
  const faces = [];
  [...detections]
    .map((detection) => ({ box: detection.boundingBox, score: detection.categories?.[0]?.score ?? 1 }))
    .sort((a, b) => b.score - a.score)
    .forEach((face) => {
      const separate = faces.every((other) => (
        !face.box || !other.box || overlapShare(face.box, other.box) <= EXTRA_FACE_MAX_OVERLAP
      ));
      if (!faces.length || (face.score >= EXTRA_FACE_MIN_CONFIDENCE && separate)) faces.push(face);
    });
  return faces.length;
};

export const classifyFaceCount = (count) => {
  if (!Number.isFinite(count) || count <= 0) return 'no_face';
  if (count > 1) return 'multiple_faces';
  return 'ok';
};

/**
 * Tracks face-count samples and returns an event to report, or null. Each
 * episode (a continuous stretch of one abnormal condition) yields at most one
 * event. A new condition only takes over after `confirmSamples` consecutive
 * samples agree, so a single-frame detector miss or false positive neither
 * starts nor breaks an episode.
 */
export const createFaceMonitor = ({
  thresholds = FACE_CONDITION_THRESHOLD_MS,
  cooldownMs = FACE_REPORT_COOLDOWN_MS,
  confirmSamples = 2,
} = {}) => {
  let condition = 'ok';
  let since = 0;
  let reported = false;
  let candidate = null;
  let candidateSince = 0;
  let candidateHits = 0;
  const lastReportedAt = new Map();

  const reset = () => {
    condition = 'ok';
    since = 0;
    reported = false;
    candidate = null;
    candidateHits = 0;
  };

  const observe = (faceCount, now) => {
    const next = classifyFaceCount(faceCount);
    if (next === condition) {
      candidate = null;
      candidateHits = 0;
    } else {
      if (candidate === next) {
        candidateHits += 1;
      } else {
        candidate = next;
        candidateSince = now;
        candidateHits = 1;
      }
      if (candidateHits >= confirmSamples) {
        condition = next;
        since = candidateSince;
        reported = false;
        candidate = null;
        candidateHits = 0;
      }
    }
    if (condition === 'ok' || reported) return null;
    if (now - since < thresholds[condition]) return null;

    reported = true;
    const previous = lastReportedAt.get(condition);
    if (previous !== undefined && now - previous < cooldownMs) return null;
    lastReportedAt.set(condition, now);
    return {
      type: condition,
      faceCount: Math.max(0, Number(faceCount) || 0),
      ...FACE_EVENTS[condition],
    };
  };

  return { observe, reset, getCondition: () => condition };
};

/**
 * Returns a function that reports true at most once per `intervalMs` for each
 * key. Used to keep bursts of browser events from flooding the API.
 */
export const createKeyedThrottle = (intervalMs) => {
  const last = new Map();
  return (key, now) => {
    const previous = last.get(key);
    if (previous !== undefined && now - previous < intervalMs) return false;
    last.set(key, now);
    return true;
  };
};

// Whitespace can differ between a page selection and the text that reaches
// the clipboard, so copied and pasted text is compared with it collapsed.
const normalizeClipboardText = (text) => (typeof text === 'string' ? text.replace(/\s+/g, ' ').trim() : '');

/**
 * The text a copy or cut takes: what the code editor put on the clipboard,
 * else the selection in a text field, else the page selection.
 */
export const copiedTextOf = (event, pageSelection = '') => {
  const handled = event?.clipboardData?.getData?.('text/plain');
  if (handled) return handled;
  const target = event?.target;
  if (target && typeof target.value === 'string' && typeof target.selectionStart === 'number') {
    return target.value.slice(target.selectionStart, target.selectionEnd ?? target.selectionStart);
  }
  return typeof pageSelection === 'string' ? pageSelection : '';
};

export const pastedTextOf = (event) => event?.clipboardData?.getData?.('text/plain') || '';

/**
 * Remembers, in memory only, the text last copied or cut on the assessment
 * page, so a paste can say whether it came from the page (a candidate moving
 * their own code around) or from somewhere else. Nothing here is sent.
 */
export const createClipboardTracker = () => {
  let lastCopied = '';
  return {
    remember: (text) => {
      const normalized = normalizeClipboardText(text);
      if (normalized) lastCopied = normalized;
    },
    cameFromPage: (text) => {
      const normalized = normalizeClipboardText(text);
      return Boolean(normalized) && normalized === lastCopied;
    },
  };
};

/**
 * Builds the violation payload for a clipboard event. Only the action, where
 * it happened, the text length and, for a paste, whether the text was copied
 * on the assessment page are recorded, never the clipboard content.
 */
export const describeClipboardEvent = (action, textLength, location, { fromPage = false } = {}) => {
  const size = Number.isFinite(textLength) && textLength > 0
    ? ` (${textLength} character${textLength === 1 ? '' : 's'})`
    : '';
  if (action === 'paste') {
    return {
      type: 'copy_paste',
      // Pasting text copied from the page itself is routine editing.
      severity: fromPage ? 'low' : 'medium',
      description: `Pasted text into the ${location}${size} that was ${fromPage ? '' : 'not '}copied on the assessment page.`,
    };
  }
  return {
    type: 'copy_paste',
    severity: 'low',
    description: `${action === 'cut' ? 'Cut' : 'Copied'} text from the ${location}${size}.`,
  };
};
