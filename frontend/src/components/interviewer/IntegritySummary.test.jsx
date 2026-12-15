import { fireEvent, render, screen, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import IntegritySummary from './IntegritySummary';

vi.mock('../../services/api', () => ({ api: { get: vi.fn() } }));

const STARTED = '2026-12-15T10:00:00Z';

const event = (id, type, severity, minute, extra = {}) => ({
  id,
  type,
  severity,
  description: `${type} at minute ${minute}`,
  timestamp: new Date(Date.parse(STARTED) + minute * 60000).toISOString(),
  screenshot_url: null,
  ...extra,
});

const integrity = (overrides = {}) => ({
  events_total: 4,
  by_severity: { critical: 0, high: 1, medium: 2, low: 1 },
  highest_severity: 'high',
  by_type: [
    { type: 'multiple_faces', count: 1, highest_severity: 'high' },
    { type: 'tab_hidden', count: 2, highest_severity: 'medium' },
    { type: 'copy_paste', count: 1, highest_severity: 'low' },
  ],
  screenshots: 1,
  events: [
    event(1, 'copy_paste', 'low', 2),
    event(2, 'tab_hidden', 'medium', 5),
    event(3, 'multiple_faces', 'high', 9, { screenshot_url: '/api/interviewer/violations/3/screenshot' }),
    event(4, 'tab_hidden', 'medium', 14),
  ],
  proctor_assigned: true,
  verdict: {
    verdict: 'integrity_concern',
    notes: 'A second person sat beside the candidate.',
    proctor_name: 'Ira Sen',
    recorded_at: '2026-12-15T11:02:00Z',
  },
  ...overrides,
});

describe('IntegritySummary', () => {
  it("shows the proctor's verdict, the counts and every event in order", () => {
    render(<IntegritySummary integrity={integrity()} startedAt={STARTED} />);

    expect(screen.getByRole('heading', { name: 'Integrity' })).toBeInTheDocument();
    expect(screen.getByText('Integrity concern')).toBeInTheDocument();
    expect(screen.getByText('A second person sat beside the candidate.')).toBeInTheDocument();
    expect(screen.getByText(/^Ira Sen, /)).toBeInTheDocument();
    expect(screen.getByText('4 events')).toBeInTheDocument();

    const severities = within(screen.getByLabelText('Events by severity'));
    expect(severities.getByText('High').nextSibling).toHaveTextContent('1');
    expect(severities.getByText('Medium').nextSibling).toHaveTextContent('2');
    expect(severities.getByText('Critical').nextSibling).toHaveTextContent('0');
    const types = within(screen.getByRole('list', { name: 'Events by type' })).getAllByRole('listitem');
    expect(types.map((item) => item.textContent)).toEqual([
      'More than one face1', 'Assessment tab hidden2', 'Copy, cut or paste1',
    ]);

    const timeline = within(screen.getByRole('list', { name: 'Integrity events in order' }));
    const entries = timeline.getAllByRole('listitem');
    expect(entries).toHaveLength(4);
    expect(entries[2]).toHaveTextContent('High');
    expect(entries[2]).toHaveTextContent('multiple_faces at minute 9');
    expect(entries[2]).toHaveTextContent('9 min into the session');
    // The image is fetched only when the reviewer asks for it.
    expect(within(entries[2]).getByRole('button', { name: 'Load evidence' })).toBeInTheDocument();
    expect(within(entries[0]).queryByRole('button')).not.toBeInTheDocument();
    expect(screen.getByText(/never change the scores/)).toBeInTheDocument();
  });

  it('shows the most severe events first and the rest on request', () => {
    const events = [
      ...Array.from({ length: 9 }, (_unused, index) => event(index + 1, 'focus_lost', 'low', index)),
      event(20, 'no_face', 'high', 30),
    ];
    render(
      <IntegritySummary
        integrity={integrity({ events, events_total: 10, by_type: [], verdict: null })}
        startedAt={STARTED}
      />,
    );

    const timeline = () => within(screen.getByRole('list', { name: 'Integrity events in order' }));
    expect(timeline().getAllByRole('listitem')).toHaveLength(8);
    expect(timeline().getAllByRole('listitem')[0]).toHaveTextContent('in the first minute');
    expect(timeline().getByText('No face visible')).toBeInTheDocument();
    expect(screen.getByText('Showing the 8 most severe of 10 events, in order.')).toBeInTheDocument();

    fireEvent.click(screen.getByRole('button', { name: 'Show all 10 events' }));

    expect(timeline().getAllByRole('listitem')).toHaveLength(10);
    expect(screen.queryByRole('button', { name: /Show all/ })).not.toBeInTheDocument();
  });

  it('says when no proctor watched and nothing was recorded', () => {
    render(
      <IntegritySummary
        integrity={integrity({
          events_total: 0,
          by_severity: { critical: 0, high: 0, medium: 0, low: 0 },
          by_type: [],
          events: [],
          proctor_assigned: false,
          verdict: null,
        })}
        startedAt={STARTED}
      />,
    );

    expect(screen.getByText('No proctor was assigned to this session, so there is no verdict.')).toBeInTheDocument();
    expect(screen.getByText('No integrity events were recorded during this assessment.')).toBeInTheDocument();
    expect(screen.queryByRole('list', { name: 'Integrity events in order' })).not.toBeInTheDocument();
  });

  it('says when the assigned proctor has not decided yet', () => {
    render(<IntegritySummary integrity={integrity({ verdict: null })} startedAt={STARTED} />);

    expect(screen.getByText('The proctor has not recorded a verdict yet.')).toBeInTheDocument();
  });
});
