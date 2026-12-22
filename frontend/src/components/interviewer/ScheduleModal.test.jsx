import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';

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

const originalTimeZone = process.env.TZ;

afterEach(() => {
  if (originalTimeZone === undefined) delete process.env.TZ;
  else process.env.TZ = originalTimeZone;
});

describe('ScheduleModal', () => {
  it('says which time zone the picked time is in', () => {
    process.env.TZ = 'America/New_York';
    renderModal({ scheduleDate: '2099-01-15', scheduleTime: '09:30' });

    expect(screen.getByText(/times are in your time zone, america\/new york \(gmt-5\)/i)).toBeInTheDocument();
    const time = screen.getByText(/9:30/).closest('time');
    expect(time).toHaveAttribute('dateTime', '2099-01-15T14:30:00.000Z');
    expect(time).toHaveTextContent(/EST|GMT-5/);
  });

  it('offers the coding exercise when scheduling', () => {
    renderModal();

    expect(screen.getByRole('heading', { name: 'Schedule assessment' })).toBeInTheDocument();
    expect(screen.getByLabelText(/include a coding exercise/i)).toBeInTheDocument();
  });

  it('follows a role whose settings decide on the coding exercise', () => {
    const candidate = (assessmentSettings) => ({ id: 7, name: 'Ada Candidate', assessmentSettings });
    const { unmount } = renderModal({
      selectedCandidate: candidate({ coding: 'always', duration_minutes: 90, scenario_count: 0 }),
    });
    expect(screen.getByLabelText(/include a coding exercise/i)).toBeChecked();
    expect(screen.getByLabelText(/include a coding exercise/i)).toBeDisabled();
    expect(screen.getByText(/this role's assessment: 90 minutes, 10 questions, a coding exercise\./i)).toBeInTheDocument();
    unmount();

    renderModal({ selectedCandidate: candidate({ coding: 'never' }), includeCoding: true });
    expect(screen.getByLabelText(/include a coding exercise/i)).not.toBeChecked();
    expect(screen.getByText(/settings leave it out/i)).toBeInTheDocument();
  });

  it('only changes the time when rescheduling and says the old link stops working', () => {
    renderModal({ mode: 'reschedule' });

    expect(screen.getByRole('heading', { name: 'Reschedule assessment' })).toBeInTheDocument();
    expect(screen.getByText(/old link stops working/i)).toBeInTheDocument();
    expect(screen.queryByLabelText(/include a coding exercise/i)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Reschedule' })).toBeDisabled();
  });
});
