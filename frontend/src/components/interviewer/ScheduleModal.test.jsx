import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import ScheduleModal from './ScheduleModal';

const renderModal = (props = {}) => render(
  <ScheduleModal
    open
    onOpenChange={vi.fn()}
    selectedCandidate={{ id: 7, name: 'Ada Candidate' }}
    scheduleDate=""
    setScheduleDate={vi.fn()}
    scheduleTime=""
    setScheduleTime={vi.fn()}
    schedulingLoading={false}
    onSchedule={vi.fn()}
    codingAvailable
    {...props}
  />,
);

describe('ScheduleModal', () => {
  it('offers the coding exercise when scheduling', () => {
    renderModal();

    expect(screen.getByRole('heading', { name: 'Schedule assessment' })).toBeInTheDocument();
    expect(screen.getByLabelText(/include a coding exercise/i)).toBeInTheDocument();
  });

  it('only changes the time when rescheduling and says the old link stops working', () => {
    renderModal({ mode: 'reschedule' });

    expect(screen.getByRole('heading', { name: 'Reschedule assessment' })).toBeInTheDocument();
    expect(screen.getByText(/old link stops working/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/include a coding exercise/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reschedule' })).toBeDisabled();
  });
});
