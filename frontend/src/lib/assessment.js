const MCQ_LETTERS = ['A', 'B', 'C', 'D'];

const STATUS_LABELS = {
  applied: 'Applied',
  pending: 'Pending',
  scheduled: 'Scheduled',
  in_progress: 'In Progress',
  expired: 'Expired',
  completed: 'Completed',
  under_review: 'Under Review',
  rejected: 'Rejected',
  hired: 'Hired',
};

const normalizeStatus = (status) => STATUS_LABELS[String(status || '').toLowerCase()]
  || status
  || 'Pending';

export const resolveCandidateStatus = (candidateStatus, assessmentStatus) => {
  const candidate = String(candidateStatus || '').toLowerCase();
  if (candidate === 'hired' || candidate === 'rejected') return normalizeStatus(candidate);

  const assessment = String(assessmentStatus || '').toLowerCase();
  // 'expired' is an unstarted assessment whose start window passed (a no-show).
  if (['scheduled', 'expired', 'in_progress', 'completed'].includes(assessment)) {
    return normalizeStatus(assessment);
  }

  return normalizeStatus(candidateStatus);
};

const normalizeIndexMap = (answers, parser) => Object.fromEntries(
  Object.entries(answers || {}).flatMap(([questionId, answer]) => {
    const normalized = parser(answer);
    return normalized === null ? [] : [[questionId, normalized]];
  }),
);

export const normalizeSavedMcqAnswers = (answers) => normalizeIndexMap(answers, (answer) => {
  if (Number.isInteger(answer) && answer >= 0 && answer <= 3) return answer;
  const letterIndex = MCQ_LETTERS.indexOf(String(answer).trim().toUpperCase());
  return letterIndex >= 0 ? letterIndex : null;
});

export const normalizeSavedPsychometricAnswers = (answers) => normalizeIndexMap(answers, (answer) => {
  const value = Number(answer);
  return Number.isInteger(value) && value >= 0 ? value : null;
});

export const CODE_LANGUAGE_OPTIONS = [
  ['python', 'Python'],
  ['javascript', 'JavaScript'],
];

export const getCodeLanguages = (problem) => CODE_LANGUAGE_OPTIONS
  .map(([language]) => language)
  .filter((language) => {
    const source = problem?.starter_code?.[language];
    return typeof source === 'string' && Boolean(source.trim());
  });

export const getStarterCode = (problem, language) => {
  const supplied = problem?.starter_code?.[language];
  if (typeof supplied === 'string' && supplied.trim()) return supplied;
  return '';
};

/** Text for the output panel after one example run (POST /api/interviewee/run-code). */
export const describeRunResult = (result = {}) => {
  const lines = [];
  if (result.output !== undefined && result.output !== null) lines.push(`Returned: ${result.output}`);
  if (result.stdout) lines.push(`Printed:\n${result.stdout}`);
  if (result.stderr) lines.push(`Error:\n${result.stderr}`);
  // Why the runner stopped the program, such as "Time limit exceeded (3000 ms)".
  if (result.message) lines.push(`Stopped: ${result.message}`);
  if (!lines.length) lines.push('(No output)');
  lines.push(`Expected: ${result.expected ?? '—'}`);
  lines.push(`Result: ${result.passed ? 'Passed' : 'Not passed'}`);
  return lines.join('\n');
};

const formatPercent = (value) => `${Math.round(Math.min(100, Math.max(0, Number(value) || 0)))}%`;

/**
 * MCQ and coding scores of a completed assessment, as the backend scored them
 * for the official result: unanswered questions and unsubmitted code count as
 * zero. A section with nothing assigned to score has a null score.
 */
export const describeSectionScores = (result = {}) => ({
  mcq: result.mcq_score == null
    ? { value: '—', detail: 'Not scored' }
    : {
      value: formatPercent(result.mcq_score),
      detail: `Answered ${result.mcq_answered ?? 0} of ${result.mcq_total ?? 0}`,
    },
  coding: result.coding_score == null
    ? { value: '—', detail: result.is_technical_role === false ? 'No coding section' : 'Not scored' }
    : {
      value: formatPercent(result.coding_score),
      detail: result.coding_submitted
        ? `${result.coding_tests_passed ?? 0} of ${result.coding_tests_total ?? 0} tests passed`
        : 'Not submitted',
    },
});

/**
 * When and under which rules version the candidate accepted the assessment
 * rules, for staff. Assessments started before acceptance was recorded have none.
 */
export const describeRulesAcceptance = (acceptance) => {
  const acceptedAt = acceptance?.accepted_at ? new Date(acceptance.accepted_at) : null;
  if (!acceptedAt || Number.isNaN(acceptedAt.getTime())) {
    return 'No rules acceptance was recorded for this assessment.';
  }
  const when = acceptedAt.toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' });
  const version = acceptance.rules_version ? ` (rules version ${acceptance.rules_version})` : '';
  return `Candidate accepted the assessment rules and monitoring on ${when}${version}.`;
};

const CAMERA_PROBLEMS = {
  blocked: {
    title: 'Camera access is blocked',
    steps: [
      "Select the camera or site settings icon in your browser's address bar.",
      'Allow camera access for this site.',
      'On a Mac, also allow your browser in System Settings, Privacy & Security, Camera.',
      'Choose Check camera again.',
    ],
  },
  missing: {
    title: 'No camera was found',
    steps: [
      'Connect a camera, or turn on the built-in camera if your laptop has a switch for it.',
      'Choose Check camera again.',
    ],
  },
  busy: {
    title: 'Your camera is in use or not responding',
    steps: [
      'Close other apps and browser tabs that use the camera, such as video calls.',
      'Choose Check camera again.',
    ],
  },
  unsupported: {
    title: "This browser can't share a camera",
    steps: [
      'Open your assessment link in a current version of Chrome, Edge, Firefox or Safari.',
      'Make sure the address starts with https://.',
    ],
  },
  unknown: {
    title: 'The camera check failed',
    steps: [
      'Reload this page and check your camera again.',
      'If it still fails, try another browser or contact your recruiter before the start window closes.',
    ],
  },
};

const CAMERA_ERROR_KINDS = {
  NotAllowedError: 'blocked',
  PermissionDeniedError: 'blocked',
  SecurityError: 'blocked',
  NotFoundError: 'missing',
  DevicesNotFoundError: 'missing',
  OverconstrainedError: 'missing',
  NotReadableError: 'busy',
  TrackStartError: 'busy',
  AbortError: 'busy',
  NotSupportedError: 'unsupported',
  TypeError: 'unsupported',
};

/** Whether a failed start asks the candidate to accept the assessment rules first. */
export const isRulesRequired = (error) => Boolean(error?.response?.data?.data?.rules_required);

/** Recovery steps for a failed camera request, keyed by the browser's error name. */
export const describeCameraError = (error) => CAMERA_PROBLEMS[CAMERA_ERROR_KINDS[error?.name] || 'unknown'];

/** A short wait such as "45 sec", "12 min" or "2 hr 5 min", rounded up. */
export const formatWaitTime = (seconds) => {
  const total = Math.max(0, Math.ceil(Number(seconds) || 0));
  if (total < 60) return `${total} sec`;
  const minutes = Math.ceil(total / 60);
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const remainder = minutes % 60;
  return remainder ? `${hours} hr ${remainder} min` : `${hours} hr`;
};

export const formatAssessmentTime = (seconds) => {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  const minutes = Math.floor(total / 60);
  const remainder = total % 60;
  return `${String(minutes).padStart(2, '0')}:${String(remainder).padStart(2, '0')}`;
};

// Read out by screen readers when it changes, so it names each limit once
// instead of the running clock.
export const describeTimeWarning = (seconds) => {
  if (seconds > 300 || seconds <= 0) return '';
  return seconds > 60 ? 'Less than 5 minutes remaining.' : 'Less than 1 minute remaining.';
};

export const finalizeAssessmentSubmission = async ({
  automatic = false,
  shouldSaveCode = false,
  saveCode,
  complete,
}) => {
  let saveError = null;
  if (shouldSaveCode) {
    try {
      await saveCode({ quiet: true });
    } catch (error) {
      saveError = error;
      if (!automatic) throw error;
    }
  }

  const result = await complete();
  return { result, saveError };
};

export const resolveAssessmentToken = (routeToken, storage = window.sessionStorage) => {
  const supplied = typeof routeToken === 'string' ? routeToken.trim() : '';
  if (supplied) {
    storage.setItem('assessmentToken', supplied);
    return supplied;
  }
  return storage.getItem('assessmentToken')?.trim() || '';
};

/**
 * Where a reopened assessment continues: the last section the candidate worked in
 * that still needs something, at the question after their last answer.
 */
export const resumePosition = ({
  questions = [], scenarios = [], mcqAnswers = {}, psychometricAnswers = {},
  hasCoding = false, codeStarted = false, codeSaved = false,
}) => {
  const place = (items, answers) => {
    const answered = items.map(({ id }) => answers[id] !== undefined);
    const last = answered.lastIndexOf(true);
    const skipped = answered.indexOf(false);
    return {
      started: last !== -1,
      done: skipped === -1,
      index: Math.max(0, last < items.length - 1 ? last + 1 : (skipped === -1 ? last : skipped)),
    };
  };
  const knowledge = place(questions, mcqAnswers);
  const workstyle = place(scenarios, psychometricAnswers);
  const sections = [
    ...(questions.length ? [{ key: 'knowledge', ...knowledge }] : []),
    ...(hasCoding ? [{ key: 'coding', started: codeStarted || codeSaved, done: codeSaved && !codeStarted }] : []),
    ...(scenarios.length ? [{ key: 'workstyle', ...workstyle }] : []),
  ];
  const latest = sections.map(({ started }) => started).lastIndexOf(true);
  const current = sections[latest] || sections[0];
  const next = current?.done ? sections[latest + 1] : null;
  return {
    section: (next || current)?.key || 'knowledge',
    mcqQuestion: knowledge.index,
    workstyleQuestion: workstyle.index,
  };
};
