// The questions of an uploaded bank as the review form holds them (#87). The
// server owns the rules: these messages match backend/question_banks.py.
const OPTION_COUNT = 4;

let nextId = 0;
const formId = () => {
  nextId += 1;
  return nextId;
};

export const newQuestion = () => ({
  id: formId(),
  question: '',
  options: Array(OPTION_COUNT).fill(''),
  correct_index: null,
  category: 'custom',
  difficulty: 'medium',
  statistics: null,
});

/** Every question gets at least four option fields; a parsed one may have more. */
export const questionsForm = (questions) => (questions || []).map((item) => {
  const options = [...(item.options || [])];
  while (options.length < OPTION_COUNT) options.push('');
  return {
    ...newQuestion(),
    question: item.question,
    options,
    correct_index: item.correct_index ?? null,
    category: item.category || 'custom',
    difficulty: item.difficulty || 'medium',
    statistics: item.statistics || null,
  };
});

const filled = (options) => options.map((option) => option.trim()).filter(Boolean);

/** Why a question cannot be used in an assessment, or null. */
export const questionProblem = ({ question, options, correct_index: correct }) => {
  if (!question.trim()) return 'Write the question.';
  const texts = filled(options);
  if (texts.length < OPTION_COUNT) return 'Fill in all four options.';
  if (texts.length > OPTION_COUNT) return 'Keep only four options: clear the others.';
  if (new Set(texts.map((text) => text.toLowerCase())).size !== OPTION_COUNT) return 'Two options are the same.';
  if (correct === null || !options[correct]?.trim()) return 'Choose the correct answer.';
  return null;
};

export const questionsPayload = (questions) => questions.map((item) => {
  const options = filled(item.options);
  return {
    question: item.question,
    options: options.length ? options : null,
    correct_answer: item.correct_index === null ? null : item.options[item.correct_index].trim() || null,
    category: item.category,
    difficulty: item.difficulty,
  };
});
