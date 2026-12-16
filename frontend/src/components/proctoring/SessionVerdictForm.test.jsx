import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterAll, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';

import SessionVerdictForm from './SessionVerdictForm';
import { api } from '../../services/api';

vi.mock('../../services/api', () => ({ api: { put: vi.fn() } }));

// The radio group measures itself; jsdom has no ResizeObserver.
class ResizeObserverStub {
  observe() {}

  unobserve() {}

  disconnect() {}
}

beforeAll(() => vi.stubGlobal('ResizeObserver', ResizeObserverStub));
afterAll(() => vi.unstubAllGlobals());

const renderForm = (props = {}) => {
  const onSaved = vi.fn();
  render(
    <SessionVerdictForm
      assessmentId={42}
      verdict={null}
      assessmentStatus="completed"
      decisionRecorded={false}
      onSaved={onSaved}
      {...props}
    />,
  );
  return onSaved;
};

describe('SessionVerdictForm', () => {
  beforeEach(() => {
    api.put.mockReset();
  });

  it('records a verdict with notes for the hiring reviewer', async () => {
    const saved = {
      verdict: 'integrity_concern',
      notes: 'A second person sat beside the candidate.',
      proctor_name: 'Ira Sen',
      recorded_at: '2026-12-15T11:02:00Z',
    };
    api.put.mockResolvedValue({ data: { status: 'success', data: saved, changed: true } });
    const onSaved = renderForm();

    fireEvent.click(screen.getByRole('radio', { name: /Integrity concern/ }));
    fireEvent.change(screen.getByLabelText(/Notes for the hiring reviewer \(required\)/), {
      target: { value: 'A second person sat beside the candidate.' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save verdict' }));

    await waitFor(() => expect(onSaved).toHaveBeenCalledWith(saved));
    expect(api.put).toHaveBeenCalledWith('/api/proctor/assessments/42/verdict', {
      verdict: 'integrity_concern',
      notes: 'A second person sat beside the candidate.',
    });
    expect(screen.getByRole('status')).toHaveTextContent(/^Saved .*The hiring reviewer can see it now\.$/);
    // Saving the same verdict again would change nothing.
    expect(screen.getByRole('button', { name: 'Update verdict' })).toBeDisabled();
  });

  it('asks for a reason before sending a verdict that is not clear', () => {
    renderForm();

    fireEvent.click(screen.getByRole('button', { name: 'Save verdict' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Choose a verdict.');

    fireEvent.click(screen.getByRole('radio', { name: /Review needed/ }));
    fireEvent.click(screen.getByRole('button', { name: 'Save verdict' }));
    expect(screen.getByRole('alert')).toHaveTextContent('Say what the hiring reviewer should look at.');
    expect(api.put).not.toHaveBeenCalled();
  });

  it('lets a clear verdict go without notes and shows what the server refused', async () => {
    api.put.mockRejectedValue({
      response: { data: { message: 'The hiring decision has been recorded, so the verdict can no longer change.' } },
    });
    renderForm({ verdict: { verdict: 'review_needed', notes: 'Check the paste.' } });

    expect(screen.getByRole('radio', { name: /Review needed/ })).toBeChecked();
    expect(screen.getByLabelText(/Notes for the hiring reviewer/)).toHaveValue('Check the paste.');
    fireEvent.click(screen.getByRole('radio', { name: /Clear/ }));
    fireEvent.change(screen.getByLabelText(/Notes for the hiring reviewer \(optional\)/), { target: { value: '' } });
    fireEvent.click(screen.getByRole('button', { name: 'Update verdict' }));

    expect(await screen.findByRole('alert')).toHaveTextContent('can no longer change');
    expect(api.put).toHaveBeenCalledWith('/api/proctor/assessments/42/verdict', { verdict: 'clear', notes: '' });
  });

  it('waits for the session to end', () => {
    renderForm({ assessmentStatus: 'in_progress' });

    expect(screen.getByText('You can record a verdict once the session has ended.')).toBeInTheDocument();
    expect(screen.queryByRole('radio')).not.toBeInTheDocument();
  });

  it('shows the verdict read-only once the hiring decision is recorded', () => {
    renderForm({ decisionRecorded: true, verdict: { verdict: 'clear', notes: 'Nothing to note.' } });

    expect(screen.getByText('Clear')).toBeInTheDocument();
    expect(screen.getByText('Nothing to note.')).toBeInTheDocument();
    expect(screen.getByText(/can no longer change/)).toBeInTheDocument();
    expect(screen.queryByRole('button')).not.toBeInTheDocument();
  });
});
