import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import InterviewerDashboardPage from './InterviewerDashboardPage';
import { api } from '../services/api';
import { listAnswer } from '../test/pagedList';

vi.mock('../services/api', () => ({
  api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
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

// The server's search and counts, as far as these tests need them.
const candidateAnswer = (url, rows = applications) => {
  const text = new URLSearchParams(url.split('?')[1]).get('q') || '';
  return listAnswer(
    rows.filter((row) => row.applied_job_title.toLowerCase().includes(text)), url,
    { summary: { total: rows.length, high_match: 1, scheduled: 0, completed: 0, hired: 0 } },
  );
};
const isCandidates = (url) => url.startsWith('/api/interviewer/candidates?');

const candidateTable = () => screen.getAllByRole('table')[0];

describe('InterviewerDashboardPage applications', () => {
  beforeEach(() => {
    api.get.mockReset();
    api.get.mockImplementation((url) => {
      if (isCandidates(url)) return Promise.resolve(candidateAnswer(url));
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

    await waitFor(() => expect(within(candidateTable()).getAllByRole('row')).toHaveLength(2));
    const rows = within(candidateTable()).getAllByRole('row').slice(1);
    expect(screen.getByText(/of 3 match/)).toBeInTheDocument();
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
    api.get.mockImplementation((url) => (isCandidates(url)
      ? Promise.resolve(candidateAnswer(url, screening))
      : Promise.resolve({ data: { code_runner: 'disabled' } })));

    renderPage();

    const rows = within(await screen.findByRole('table')).getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent('Screening');
    expect(rows[0]).not.toHaveTextContent('0%');
    expect(rows[1]).toHaveTextContent('Not scored');
    expect(within(rows[1]).getByTitle('The file is password protected.')).toBeInTheDocument();
  });
});

describe('InterviewerDashboardPage for recruiters and sector admins', () => {
  const interviewer = auth.user;
  const roles = [
    {
      id: 3, title: 'Backend Engineer', status: 'active', sector_id: 2, sector_name: 'Engineering',
      department: 'Platform', work_mode: 'Remote', required_skills: 'Python, Flask', preferred_skills: '',
      required_skills_list: ['Python', 'Flask'], preferred_skills_list: [], min_experience: 2,
      max_experience: 5, employment_type: 'full-time', experience_level: 'mid', closes_at: null,
    },
    {
      id: 4, title: 'Data Analyst', status: 'paused', sector_id: 2, sector_name: 'Engineering',
      required_skills: 'SQL', required_skills_list: ['SQL'], preferred_skills_list: [],
    },
  ];
  const matchesFor3 = [{
    id: 1, candidate_id: 12, job_id: 3, name: 'Grace Candidate', email: 'grace@example.test',
    match_score: 82, skill_match_score: 85, experience_match_score: 80, status: 'auto_matched',
    applied_job_id: 3, applied_job_title: 'Backend Engineer', job_application_id: 12,
  }];
  let suggestions;

  beforeEach(() => {
    suggestions = [];
    api.get.mockReset();
    api.post.mockReset();
    api.get.mockImplementation((url) => {
      if (isCandidates(url)) return Promise.resolve(candidateAnswer(url));
      if (url.startsWith('/api/jobs/postings?status=all')) return Promise.resolve(listAnswer(roles, url));
      if (url === '/api/jobs/sectors') {
        return Promise.resolve({ data: { data: [{ id: 2, name: 'Engineering' }, { id: 3, name: 'Sales' }] } });
      }
      if (url === '/api/jobs/postings/3/candidates') return Promise.resolve({ data: { data: matchesFor3 } });
      if (url === '/api/jobs/matches/7') return Promise.resolve({ data: { data: suggestions } });
      if (url === '/api/tasks/55') {
        return Promise.resolve({ data: { data: { id: 55, state: 'succeeded', result: { matches: [] } } } });
      }
      return Promise.resolve({ data: { code_runner: 'disabled' } });
    });
  });

  afterEach(() => {
    auth.user = interviewer;
  });

  const openJobs = async () => {
    fireEvent.mouseDown(await screen.findByRole('tab', { name: 'Jobs' }));
    return screen.findByRole('table', { name: 'Job postings' });
  };

  it.each(['recruiter', 'sector_admin'])("gives a %s their sector's roles and matches", async (role) => {
    auth.user = { name: 'Rhea Recruiter', role, sector_id: 2 };
    renderPage();

    const table = await openJobs();

    expect(await screen.findByText('Roles in Engineering')).toBeInTheDocument();
    expect(within(table).getByText('Backend Engineer')).toBeInTheDocument();
    expect(within(table).getByText('paused')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Add sector' })).not.toBeInTheDocument();
    expect(screen.queryByText('Sales')).not.toBeInTheDocument();

    fireEvent.click(within(table).getByRole('button', { name: 'View matches for Backend Engineer' }));

    const matches = await screen.findByRole('region', { name: 'Matched candidates' });
    expect(matches).toHaveTextContent('Results for Backend Engineer.');
    expect(within(matches).getByText('Grace Candidate')).toBeInTheDocument();
    expect(within(matches).getByRole('button', { name: 'Confirm Grace Candidate match' })).toBeEnabled();
  });

  it('creates a role in the sector of the session, without AI writing help', async () => {
    auth.user = { name: 'Rhea Recruiter', role: 'recruiter', sector_id: 2 };
    api.post.mockResolvedValue({ status: 201, data: { data: { id: 9 } } });
    renderPage();
    await openJobs();
    await screen.findByText('Roles in Engineering');

    fireEvent.click(screen.getByRole('button', { name: 'Create role' }));
    const dialog = await screen.findByRole('dialog');
    const sector = within(dialog).getByLabelText('Sector');
    expect(sector).toHaveValue('Engineering');
    expect(sector).toHaveAttribute('readonly');
    fireEvent.change(within(dialog).getByLabelText('Role title'), { target: { value: 'Platform Engineer' } });
    fireEvent.change(within(dialog).getByLabelText(/Required skills/), { target: { value: 'Go, Kubernetes' } });
    expect(within(dialog).queryByRole('button', { name: 'Refine with AI' })).not.toBeInTheDocument();
    fireEvent.click(within(dialog).getByRole('button', { name: 'Create role' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledTimes(1));
    const [url, payload] = api.post.mock.calls[0];
    expect(url).toBe('/api/jobs/postings');
    expect(payload).toEqual(expect.objectContaining({ title: 'Platform Engineer', required_skills: 'Go, Kubernetes' }));
    expect(payload).not.toHaveProperty('sector_id');
  });

  it('finds matching roles for a candidate from their details', async () => {
    auth.user = { name: 'Rhea Recruiter', role: 'recruiter', sector_id: 2 };
    api.post.mockImplementation(() => {
      suggestions = [
        { job_id: 3, job_title: 'Backend Engineer', match_score: 91, status: 'auto_matched' },
        { job_id: 5, job_title: 'Platform Engineer', department: 'Platform', match_score: 77, status: 'auto_matched' },
      ];
      return Promise.resolve({ status: 202, data: { data: { task: { id: 55 } } } });
    });
    renderPage();
    const table = await screen.findByRole('table');

    fireEvent.click(within(table).getAllByRole('button', { name: 'View Ada Candidate' })[0]);
    const dialog = await screen.findByRole('dialog');
    const section = within(dialog).getByRole('region', { name: 'Role suggestions' });
    expect(await within(section).findByText('No roles in your sector have been suggested yet.')).toBeInTheDocument();

    fireEvent.click(within(section).getByRole('button', { name: 'Find matching roles' }));

    const list = await within(section).findByRole('list', { name: 'Suggested roles' });
    expect(api.post).toHaveBeenCalledWith('/api/jobs/match-candidate', { candidate_id: 7 });
    const items = within(list).getAllByRole('listitem');
    expect(items[0]).toHaveTextContent('Backend Engineer');
    expect(items[0]).toHaveTextContent('Already applied for this role');
    expect(items[1]).toHaveTextContent('Platform Engineer');
    expect(items[1]).toHaveTextContent('77%');
  });

  it('keeps interviewers to the candidate queue', async () => {
    renderPage();
    await screen.findByRole('table');

    expect(screen.queryByRole('tab', { name: 'Jobs' })).not.toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalledWith(expect.stringContaining('/api/jobs/postings'));

    fireEvent.click(within(candidateTable()).getAllByRole('button', { name: 'View Ada Candidate' })[0]);
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).queryByRole('region', { name: 'Role suggestions' })).not.toBeInTheDocument();
  });

  it('shows a bounced invitation and sends a new link to the corrected address', async () => {
    const bounced = {
      ...applications[2], status: 'under_review', assessment_status: 'scheduled',
      invitation_problem: 'The address did not accept the email: No such user',
    };
    api.get.mockImplementation((url) => Promise.resolve(candidateAnswer(url, [bounced])));
    api.post.mockResolvedValue({ data: { data: { email_sent: true, assessment_link: 'https://x.test/a#token=1' } } });
    renderPage();

    expect((await screen.findAllByText('Invitation not delivered')).length).toBeGreaterThan(0);
    fireEvent.click(screen.getAllByRole('button', { name: /fix grace candidate's email/i })[0]);
    const dialog = await screen.findByRole('dialog', { name: 'Invitation not delivered' });
    expect(within(dialog).getByText(/no such user/i)).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();

    const email = within(dialog).getByLabelText('Candidate email');
    expect(email).toHaveValue('grace@example.test');
    fireEvent.change(email, { target: { value: 'grace.fixed@example.test' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Send new link' }));

    await waitFor(() => expect(api.post).toHaveBeenCalledWith(
      '/api/interviewer/candidates/12/schedule/resend',
      expect.objectContaining({ email: 'grace.fixed@example.test' }),
    ));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
  });

  it('rejects someone only after a confirmation', async () => {
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false);
    api.get.mockImplementation((url) => Promise.resolve(candidateAnswer(url)));
    api.post.mockResolvedValue({ data: { data: { email_sent: true } } });
    renderPage();
    const [reject] = await screen.findAllByRole('button', { name: 'Reject Grace Candidate' });

    fireEvent.click(reject);
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('Reject Grace Candidate?'));
    expect(api.post).not.toHaveBeenCalled();

    confirm.mockReturnValue(true);
    fireEvent.click(reject);
    await waitFor(() => expect(api.post).toHaveBeenCalledWith(
      '/api/interviewer/candidates/12/reject', expect.anything(),
    ));
    confirm.mockRestore();
  });

  it('picks up changes made by others while the page is open', async () => {
    let rows = [applications[2]];
    api.get.mockImplementation((url) => Promise.resolve(candidateAnswer(url, rows)));
    renderPage();
    await screen.findAllByText('Grace Candidate');

    rows = applications;
    fireEvent(document, new Event('visibilitychange'));

    expect((await screen.findAllByText('Ada Candidate')).length).toBeGreaterThan(0);
  });
});
