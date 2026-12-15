import { fireEvent, render, screen, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import AssessmentReview from './AssessmentReview';
import { api } from '../../services/api';

vi.mock('../../services/api', () => ({ api: { get: vi.fn() } }));
vi.mock('./CodeViewer', () => ({
  default: ({ code, label }) => <pre data-testid="code-viewer" aria-label={label}>{code}</pre>,
}));

const CODE = 'def double(value):\n    return value * 2 if value else 1\n';

const review = (coding = {}) => ({
  assessment_id: 42,
  sections: {
    mcq_correct: 1, mcq_answered: 2, mcq_total: 3, coding_tests_passed: 2, coding_tests_total: 4,
  },
  mcq: [
    {
      number: 1, question: 'Which keyword defines a function?', options: ['func', 'def', 'lambda', 'fn'],
      correct_option: 1, selected_option: 1, answered: true, is_correct: true,
    },
    {
      number: 2, question: 'What does len([1, 2, 3]) return?', options: ['2', '3', '4', 'C'],
      correct_option: 1, selected_option: 3, answered: true, is_correct: false,
    },
    {
      number: 3, question: 'Which status means Not Found?', options: ['200', '301', '404', '500'],
      correct_option: 2, selected_option: null, answered: false, is_correct: false,
    },
  ],
  psychometric: [
    {
      number: 1, trait: 'teamwork', scenario: "A teammate's change breaks the build.",
      options: ['Revert it quietly', 'Pair with them on a fix'], best_option: 1, selected_option: 1, answered: true,
    },
    {
      number: 2, trait: 'resilience', scenario: 'Your design is rejected late.',
      options: ['Ask what to change', 'Argue'], best_option: 0, selected_option: 1, answered: true,
    },
  ],
  coding: {
    problem: { title: 'Double it' },
    submitted: true,
    language: 'python',
    code: CODE,
    submitted_at: '2026-12-15T09:30:00Z',
    results_recorded: true,
    examples: { passed: 2, total: 2 },
    hidden_tests: { passed: 0, total: 2 },
    tests: [
      { number: 1, hidden: false, input: '2', expected: '4', passed: true, output: '4', stdout: 'checking 2', stderr: '' },
      { number: 2, hidden: false, input: '5', expected: '10', passed: true, output: '10', stdout: '', stderr: '' },
      {
        number: 3, hidden: true, input: '-3', expected: '-6', passed: false, output: null, stdout: '',
        stderr: 'ValueError: negative', exit_code: 1,
      },
      { number: 4, hidden: true, input: '0', expected: '0', passed: false, output: '1', stdout: '', stderr: '' },
    ],
    ...coding,
  },
});

const open = async (data) => {
  api.get.mockResolvedValueOnce({ data: { data: data } });
  render(<AssessmentReview assessmentId={42} />);
  fireEvent.click(screen.getByRole('button', { name: 'Show answers and code' }));
  return screen.findByRole('heading', { name: 'Multiple choice' });
};

describe('AssessmentReview', () => {
  beforeEach(() => {
    api.get.mockReset();
  });

  it('loads the answers only when the reviewer asks for them', async () => {
    render(<AssessmentReview assessmentId={42} />);
    expect(api.get).not.toHaveBeenCalled();

    api.get.mockResolvedValueOnce({ data: { data: review() } });
    fireEvent.click(screen.getByRole('button', { name: 'Show answers and code' }));

    expect(await screen.findByRole('heading', { name: 'Multiple choice' })).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith('/api/interviewer/assessments/42/review');
    expect(screen.queryByRole('button', { name: 'Show answers and code' })).not.toBeInTheDocument();
  });

  it("marks each question's answer against the correct one", async () => {
    await open(review());

    expect(screen.getByText('1 of 3 correct, 1 not answered')).toBeInTheDocument();
    const [first, second, third] = within(screen.getByRole('heading', { name: 'Multiple choice' }).parentElement.parentElement)
      .getAllByRole('listitem')
      .filter((item) => item.querySelector('ul'));
    expect(within(first).getByText('Correct')).toBeInTheDocument();
    expect(within(first).getByText("Candidate's answer, correct")).toBeInTheDocument();
    expect(within(second).getByText('Incorrect')).toBeInTheDocument();
    expect(within(second).getByText("Candidate's answer").closest('li')).toHaveTextContent('D.C');
    expect(within(second).getByText('Correct answer').closest('li')).toHaveTextContent('B.3');
    expect(within(third).getByText('Not answered')).toBeInTheDocument();

    expect(screen.getByText('1 of 2 matched the best response')).toBeInTheDocument();
    expect(screen.getByText('Best choice')).toBeInTheDocument();
    expect(screen.getByText('Not the best choice')).toBeInTheDocument();
  });

  it('shows the submitted code and what each test did', async () => {
    await open(review());

    expect(screen.getByTestId('code-viewer')).toHaveTextContent('return value * 2 if value else 1');
    expect(screen.getByTestId('code-viewer')).toHaveAccessibleName('Submitted Python code');
    expect(screen.getByText('2 of 4 tests passed')).toBeInTheDocument();
    expect(screen.getByText('Examples').nextElementSibling).toHaveTextContent('2 of 2 passed');
    expect(screen.getByText('Hidden tests').nextElementSibling).toHaveTextContent('0 of 2 passed');

    const tests = within(screen.getByRole('list', { name: 'Test results' })).getAllByRole('listitem');
    expect(tests).toHaveLength(4);
    expect(within(tests[0]).getByText('Example 1')).toBeInTheDocument();
    expect(within(tests[0]).getByText('Passed')).toBeInTheDocument();
    expect(within(tests[2]).getByText('Hidden test 3')).toBeInTheDocument();
    expect(within(tests[2]).getByText('Failed')).toBeInTheDocument();
    // Failed tests start open, with the error and the missing return value.
    expect(tests[2].querySelector('details')).toHaveAttribute('open');
    expect(within(tests[2]).getByText('ValueError: negative')).toBeInTheDocument();
    expect(within(tests[2]).getByText('Nothing: the function did not return')).toBeInTheDocument();
    expect(tests[0].querySelector('details')).not.toHaveAttribute('open');
  });

  it('says when test results were not recorded or no code was sent', async () => {
    await open(review({
      results_recorded: false,
      examples: { passed: null, total: 2 },
      hidden_tests: { passed: null, total: 2 },
      tests: review().coding.tests.map((test) => ({ ...test, passed: null, output: null, stderr: null })),
    }));

    expect(screen.getByText(/saved before each test's result was kept/)).toBeInTheDocument();
    expect(screen.getAllByText('Result not recorded')).toHaveLength(4);
  });

  it('says when no code was submitted', async () => {
    await open(review({
      submitted: false, code: null, language: null, results_recorded: false,
      tests: review().coding.tests.map((test) => ({ ...test, passed: null })),
    }));

    expect(screen.getByText('No code was submitted, so the coding section scores 0.')).toBeInTheDocument();
    expect(screen.queryByTestId('code-viewer')).not.toBeInTheDocument();
    expect(screen.getAllByText('Not run')).toHaveLength(4);
  });

  it('explains a failure and lets the reviewer try again', async () => {
    api.get.mockRejectedValueOnce({ response: { data: { message: 'Access denied to this assessment' } } });
    render(<AssessmentReview assessmentId={42} />);
    fireEvent.click(screen.getByRole('button', { name: 'Show answers and code' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Access denied to this assessment');

    api.get.mockResolvedValueOnce({ data: { data: review() } });
    fireEvent.click(within(alert).getByRole('button', { name: 'Try again' }));
    expect(await screen.findByRole('heading', { name: 'Multiple choice' })).toBeInTheDocument();
  });
});
