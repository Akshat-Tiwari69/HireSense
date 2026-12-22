import { describe, expect, it } from 'vitest';

import { newQuestion, questionProblem, questionsForm, questionsPayload } from './questionBank';

const complete = { ...newQuestion(), question: 'Why?', options: ['a', 'b', 'c', 'd'], correct_index: 2 };

describe('question bank form', () => {
  it.each([
    [{}, null],
    [{ question: ' ' }, 'Write the question.'],
    [{ options: ['a', 'b', '', 'd'] }, 'Fill in all four options.'],
    [{ options: ['a', 'b', 'c', 'd', 'e'] }, 'Keep only four options: clear the others.'],
    [{ options: ['a', 'A ', 'c', 'd'] }, 'Two options are the same.'],
    [{ correct_index: null }, 'Choose the correct answer.'],
  ])('finds what a question still needs (%o)', (changes, problem) => {
    expect(questionProblem({ ...complete, ...changes })).toBe(problem);
  });

  it('drops cleared options and keeps the chosen answer', () => {
    const [form] = questionsForm([{ question: 'Why?', options: ['a', 'b', 'c', 'd', 'e'], correct_index: 4 }]);
    form.options[1] = '';
    expect(questionProblem(form)).toBeNull();
    expect(questionsPayload([form])[0]).toMatchObject({ options: ['a', 'c', 'd', 'e'], correct_answer: 'e' });
  });
});
