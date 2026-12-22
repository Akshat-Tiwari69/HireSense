// How a role's assessment is run and scored (#88). The server owns the rules:
// the defaults and limits here match backend/assessment_settings.py.
const DEFAULTS = Object.freeze({
  duration_minutes: 60,
  mcq_count: 10,
  mcq_difficulty: 'mixed',
  bank_share: 100,
  scenario_count: 3,
  coding: 'optional',
  coding_difficulty: 'medium',
  technical_weight: 70,
  mcq_weight: 60,
  hire_threshold: 70,
  review_threshold: 50,
  proctoring: true,
});

export const SETTING_LIMITS = Object.freeze({
  duration_minutes: [10, 240],
  mcq_count: [1, 30],
  bank_share: [0, 100],
  scenario_count: [0, 5],
  technical_weight: [0, 100],
  mcq_weight: [0, 100],
  hire_threshold: [1, 100],
  review_threshold: [0, 100],
});

/** Complete settings from the API's, which are missing on older data. */
export const assessmentSettings = (settings) => ({ ...DEFAULTS, ...settings });

/** Settings as form values: number fields hold text while they are edited. */
export const assessmentSettingsForm = (settings) => Object.fromEntries(
  Object.entries(assessmentSettings(settings))
    .map(([name, value]) => [name, name in SETTING_LIMITS ? String(value) : value]),
);

export const assessmentSettingsPayload = (form) => Object.fromEntries(
  Object.entries(assessmentSettings(form))
    .map(([name, value]) => [name, name in SETTING_LIMITS ? parseInt(value, 10) : value]),
);

const count = (value, one, many) => `${value} ${Number(value) === 1 ? one : many}`;

const CODING_NOTES = {
  always: 'a coding exercise',
  optional: 'coding exercise optional',
};

/** What an assessment holds, such as "60 minutes, 10 questions, 3 scenarios". */
export const describeAssessment = (settings, coding) => {
  let codingNote = CODING_NOTES[settings.coding];
  if (coding !== undefined) codingNote = coding ? CODING_NOTES.always : null;
  return [
    count(settings.duration_minutes || 0, 'minute', 'minutes'),
    count(settings.mcq_count || 0, 'question', 'questions'),
    Number(settings.scenario_count) ? count(settings.scenario_count, 'scenario', 'scenarios') : null,
    codingNote,
    settings.proctoring ? null : 'not proctored',
  ].filter(Boolean).join(', ');
};

/** How the official scores were combined, for the reviewer. */
export const describeScoring = (settings, coding) => {
  const parts = [];
  if (settings.scenario_count) {
    parts.push(`Overall is ${settings.technical_weight}% technical and ${100 - settings.technical_weight}% psychometric.`);
  }
  if (coding) {
    parts.push(`Technical is ${settings.mcq_weight}% MCQ and ${100 - settings.mcq_weight}% coding.`);
  }
  parts.push(`Hire is recommended from ${settings.hire_threshold}%, an interview from ${settings.review_threshold}%.`);
  return parts.join(' ');
};
