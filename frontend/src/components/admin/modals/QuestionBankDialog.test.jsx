import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../../../services/api';
import QuestionBankDialog from './QuestionBankDialog';

const { toast } = vi.hoisted(() => ({ toast: vi.fn() }));
vi.mock('../../../hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const question = (number, extra = {}) => ({
  question: `Question ${number}?`,
  options: ['one', 'two', 'three', 'four'],
  correct_answer: 'two',
  correct_index: 1,
  category: 'java',
  difficulty: 'hard',
  problem: null,
  statistics: null,
  ...extra,
});

const bank = (extra = {}) => ({
  id: 7,
  filename: 'java.pdf',
  is_active: false,
  jobs: [],
  sectors: [],
  raw_text_preview: '',
  parsed_questions: [
    question(1, { statistics: { served: 4, answered: 3, correct_percent: 67, average_seconds: 30 } }),
    question(2, { options: null, correct_answer: null, correct_index: null }),
  ],
  ...extra,
});

const props = () => ({
  bankId: 7,
  jobs: [{ id: 1, name: 'Java developer' }],
  sectors: [{ id: 5, name: 'Engineering' }],
  onClose: vi.fn(),
  onSaved: vi.fn(),
});

const open = async (data, given = props()) => {
  vi.spyOn(api, 'get').mockResolvedValue({ data: { data } });
  render(<QuestionBankDialog {...given} />);
  await screen.findByLabelText('Question 1');
  return given;
};

beforeEach(() => { vi.spyOn(api, 'put').mockResolvedValue({ data: {} }); });
afterEach(() => vi.restoreAllMocks());

describe('QuestionBankDialog', () => {
  it('corrects a question, attaches the bank and activates it', async () => {
    const given = await open(bank());
    const approve = screen.getByRole('button', { name: 'Approve and activate' });

    expect(screen.getByText('Given to 4 candidates, 67% of 3 answers correct, 30 seconds on average')).toBeInTheDocument();
    expect(screen.getByText('1 of 2 needs a fix')).toBeInTheDocument();
    expect(approve).toBeDisabled();

    ['red', 'green', 'blue', 'grey'].forEach((text, index) => {
      fireEvent.change(screen.getByLabelText(`Question 2, option ${'ABCD'[index]}`), { target: { value: text } });
    });
    expect(screen.getByText('Choose the correct answer.')).toBeInTheDocument();
    fireEvent.click(screen.getByLabelText('Option C is the correct answer to question 2'));
    fireEvent.click(screen.getByLabelText('Java developer'));
    fireEvent.click(screen.getByLabelText('Engineering'));
    expect(approve).toBeEnabled();
    fireEvent.click(approve);

    await waitFor(() => expect(given.onClose).toHaveBeenCalled());
    expect(given.onSaved).toHaveBeenCalled();
    expect(api.put).toHaveBeenCalledWith('/api/admin/question-bank/7', {
      questions: [
        { question: 'Question 1?', options: ['one', 'two', 'three', 'four'], correct_answer: 'two', category: 'java', difficulty: 'hard' },
        { question: 'Question 2?', options: ['red', 'green', 'blue', 'grey'], correct_answer: 'blue', category: 'java', difficulty: 'hard' },
      ],
      job_ids: [1],
      sector_ids: [5],
      is_active: true,
    });
  });

  it('saves an unfinished bank for later, without the deleted question', async () => {
    await open(bank());
    fireEvent.click(screen.getByRole('button', { name: 'Delete question 1' }));
    fireEvent.click(screen.getByRole('button', { name: 'Add question' }));
    expect(screen.getByRole('button', { name: 'Add question' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Save for later' }));

    await waitFor(() => expect(api.put).toHaveBeenCalled());
    const [, body] = api.put.mock.calls[0];
    expect(body.is_active).toBe(false);
    expect(body.questions.map((item) => [item.question, item.options, item.correct_answer])).toEqual([
      ['Question 2?', null, null], ['', null, null],
    ]);
  });

  it('keeps an attached role that is no longer listed, and shows why saving failed', async () => {
    api.put.mockRejectedValue(Object.assign(new Error('400'), { response: { data: { message: 'A chosen role no longer exists.' } } }));
    const given = await open(bank({
      is_active: true, jobs: [{ id: 9, name: 'Closed role' }], parsed_questions: [question(1)],
    }));
    const roles = screen.getByRole('group', { name: 'Use for these roles' });
    expect(within(roles).getByLabelText('Closed role')).toBeChecked();
    expect(screen.queryByRole('button', { name: 'Save for later' })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByRole('alert')).toHaveTextContent('A chosen role no longer exists.');
    expect(given.onClose).not.toHaveBeenCalled();
  });

  it('asks before it throws changes away', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    const given = await open(bank());
    fireEvent.change(screen.getByLabelText('Question 1'), { target: { value: 'Changed?' } });
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(given.onClose).not.toHaveBeenCalled();
    confirm.mockReturnValue(true);
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    expect(given.onClose).toHaveBeenCalled();
  });

  it('says when the bank cannot be loaded', async () => {
    vi.spyOn(api, 'get').mockRejectedValue(new Error('offline'));
    render(<QuestionBankDialog {...props()} />);
    expect(await screen.findByRole('alert')).toHaveTextContent('could not be loaded');
  });
});
