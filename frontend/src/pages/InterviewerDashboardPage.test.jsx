import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import InterviewerDashboardPage from './InterviewerDashboardPage';
import { api } from '../services/api';

vi.mock('../services/api', () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));

// The page reloads when these functions change, so each must keep one identity.
const { auth, toast } = vi.hoisted(() => ({
  auth: { user: { name: 'Ivy Interviewer', role: 'interviewer' }, signOut: () => {} },
  toast: () => {},
}));

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => auth,
}));

vi.mock('../hooks/use-toast', () => ({
  useToast: () => ({ toast }),
}));

// Two applications from one person, and one from someone else.
const applications = [
  {
    id: 7,
    name: 'Ada Candidate',
    email: 'ada@example.test',
    match_score: 91,
    shortlist_status: 'High Match',
    status: 'applied',
    applied_job_id: 3,
    applied_job_title: 'Backend Engineer',
    other_applications: [
      { id: 9, job_id: 4, job_title: 'Data Analyst', status: 'under_review', applied_at: '2026-11-02T06:00:00Z' },
    ],
  },
  {
    id: 9,
    name: 'Ada Candidate',
    email: 'ada@example.test',
    match_score: 74,
    status: 'under_review',
    applied_job_id: 4,
    applied_job_title: 'Data Analyst',
    other_applications: [
      { id: 7, job_id: 3, job_title: 'Backend Engineer', status: 'applied', applied_at: '2026-12-01T06:00:00Z' },
    ],
  },
  {
    id: 12,
    name: 'Grace Candidate',
    email: 'grace@example.test',
    match_score: 68,
    status: 'applied',
    applied_job_id: 3,
    applied_job_title: 'Backend Engineer',
    other_applications: [],
  },
];

const renderPage = () => render(
  <MemoryRouter>
    <InterviewerDashboardPage />
  </MemoryRouter>,
);

const candidateTable = () => screen.getAllByRole('table')[0];

describe('InterviewerDashboardPage applications', () => {
  beforeEach(() => {
    api.get.mockReset();
    api.get.mockImplementation((url) => {
      if (url === '/api/interviewer/candidates') {
        return Promise.resolve({ data: { data: applications } });
      }
      return Promise.resolve({ data: { code_runner: 'disabled' } });
    });
  });

  it("shows each application's role and the person's other applications", async () => {
    renderPage();

    const table = await screen.findByRole('table');
    const rows = within(table).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent('Backend Engineer');
    expect(rows[0]).toHaveTextContent('1 other application');
    expect(rows[1]).toHaveTextContent('Data Analyst');
    expect(rows[2]).toHaveTextContent('Backend Engineer');
    expect(rows[2]).not.toHaveTextContent('other application');
  });

  it('finds applications by role', async () => {
    renderPage();
    await screen.findByRole('table');

    fireEvent.change(screen.getByLabelText('Search candidates'), { target: { value: 'data analyst' } });

    const rows = within(candidateTable()).getAllByRole('row').slice(1);
    expect(rows).toHaveLength(1);
    expect(rows[0]).toHaveTextContent('Data Analyst');
    expect(rows[0]).toHaveTextContent('74%');
  });

  it('opens the details of one application with the others listed', async () => {
    renderPage();
    const table = await screen.findByRole('table');

    fireEvent.click(within(table).getAllByRole('button', { name: 'View Ada Candidate' })[0]);

    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText('Applied for', { exact: false })).toHaveTextContent('Applied for Backend Engineer');
    const others = within(dialog).getByRole('region', { name: 'Other applications' });
    expect(others).toHaveTextContent('Data Analyst');
    expect(others).toHaveTextContent(/under review/i);
  });
});

describe('InterviewerDashboardPage resume screening', () => {
  beforeEach(() => {
    api.get.mockReset();
  });

  it('marks applications whose resume is still being screened or could not be', async () => {
    const screening = [
      { ...applications[2], id: 20, match_score: 0, analysis_status: 'pending', analysis_error: null },
      {
        ...applications[2], id: 21, name: 'Lin Candidate', match_score: 0,
        analysis_status: 'failed', analysis_error: 'The file is password protected.',
      },
    ];
    api.get.mockImplementation((url) => (url === '/api/interviewer/candidates'
      ? Promise.resolve({ data: { data: screening } })
      : Promise.resolve({ data: { code_runner: 'disabled' } })));

    renderPage();

    const rows = within(await screen.findByRole('table')).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('Screening');
    expect(rows[0]).not.toHaveTextContent('0%');
    expect(rows[1]).toHaveTextContent('Not scored');
    expect(within(rows[1]).getByTitle('The file is password protected.')).toBeInTheDocument();
  });
});
