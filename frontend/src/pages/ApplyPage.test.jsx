import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { PRIVACY_NOTICE_VERSION } from '../lib/privacy';
import { api } from '../services/api';
import ApplyPage from './ApplyPage';

const JOB = { id: 7, title: 'Data Analyst' };

const renderApply = (path = '/apply/7') => render(
  <MemoryRouter initialEntries={[path]}>
    <Routes><Route path="/apply" element={<ApplyPage />} /><Route path="/apply/:jobId" element={<ApplyPage />} /></Routes>
  </MemoryRouter>,
);

const READ = {
  read: true,
  details: { name: 'Meera Iyer', email: 'meera@example.com', phone: '+919876543210' },
  suggestions: [
    { job_id: 9, title: 'BI Developer', reasons: ['Your resume mentions SQL and Tableau.'] },
    { job_id: 7, title: 'Data Analyst', reasons: ['Your resume mentions SQL.'] },
    { job_id: 99, title: 'Closed role', reasons: ['Your resume mentions SQL.'] },
  ],
};
const JOBS = [JOB, { id: 9, title: 'BI Developer' }, { id: 11, title: 'Welder' }];

const answerPosts = (read = READ, job = JOB) => vi.spyOn(api, 'post').mockImplementation(async (url) => {
  if (url !== '/api/resume/read') return { data: { data: { selected_job: job } } };
  if (read instanceof Error) throw read;
  return { data: { data: read } };
});
const refusal = (status, message) => Object.assign(new Error(message), { response: { status, data: { message } } });
const consent = () => fireEvent.click(screen.getByRole('checkbox', { name: /candidate privacy notice/ }));
const chooseResume = (name = 'resume.pdf') => fireEvent.change(screen.getByLabelText('Resume file'), {
  target: { files: [new File(['%PDF-1.7'], name, { type: 'application/pdf' })] },
});
const submit = () => fireEvent.click(screen.getByRole('button', { name: /Submit application/ }));
const sent = (post) => post.mock.calls.filter(([url]) => url === '/api/resume/upload').map(([, form]) => form);

beforeEach(() => {
  vi.spyOn(api, 'get').mockResolvedValue({ data: { data: JOBS } });
  vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ApplyPage, resume first', () => {
  it('reads the resume only once the applicant has agreed to the privacy notice', async () => {
    const post = answerPosts();
    renderApply();
    chooseResume();

    expect(screen.getByText(/Agree to the privacy notice above/)).toBeInTheDocument();
    expect(screen.queryByLabelText('Full name')).not.toBeInTheDocument();
    expect(post).not.toHaveBeenCalled();

    consent();
    expect(await screen.findByLabelText('Full name')).toHaveValue('Meera Iyer');
    expect(screen.getByLabelText('Email address')).toHaveValue('meera@example.com');
    const [url, form] = post.mock.calls[0];
    expect(url).toBe('/api/resume/read');
    expect(form.get('privacy_notice_version')).toBe(PRIVACY_NOTICE_VERSION);
  });

  it("keeps the link's role chosen, and sends the confirmed details", async () => {
    const post = answerPosts();
    renderApply();
    consent();
    chooseResume();

    fireEvent.change(await screen.findByLabelText('Full name'), { target: { value: 'Meera R. Iyer' } });
    expect(screen.getByRole('radio', { name: /Data Analyst.*The role you opened.*mentions SQL/ })).toBeChecked();
    expect(screen.getByRole('radio', { name: /BI Developer.*SQL and Tableau/ })).not.toBeChecked();
    expect(screen.queryByText('Closed role')).not.toBeInTheDocument();
    submit();

    expect(await screen.findByText('Thank you, Meera R. Iyer.')).toBeInTheDocument();
    const [form] = sent(post);
    expect(form.get('privacy_notice_version')).toBe(PRIVACY_NOTICE_VERSION);
    expect(form.get('job_id')).toBe('7');
    expect(form.get('name')).toBe('Meera R. Iyer');
    expect(form.get('phone')).toBe('+919876543210');
  });

  it('asks for a role without a link, and lets the team choose one', async () => {
    const post = answerPosts({ ...READ, suggestions: [] }, null);
    renderApply('/apply');
    consent();
    chooseResume();

    expect(await screen.findByText(/No open role is a clear match/)).toBeInTheDocument();
    submit();
    expect(screen.getByText('Choose a role, or let the team choose.')).toBeInTheDocument();
    expect(sent(post)).toHaveLength(0);

    fireEvent.click(screen.getByRole('radio', { name: /Let the team choose/ }));
    submit();
    expect(await screen.findByText(/The team will look for a role that fits you/)).toBeInTheDocument();
    expect(sent(post)[0].get('job_id')).toBe('any');
  });

  it('lets the applicant type when the resume cannot be read', async () => {
    answerPosts(refusal(500, 'nope'));
    renderApply();
    consent();
    chooseResume();

    expect(await screen.findByLabelText('Full name')).toHaveValue('');
    expect(screen.getByText(/could not be read just now, so type your details/)).toBeInTheDocument();
  });

  it('says why a file is refused', async () => {
    answerPosts(refusal(400, 'This file is not a real PDF.'));
    renderApply();
    consent();
    chooseResume();

    expect(await screen.findByText('This file is not a real PDF.')).toBeInTheDocument();
    expect(screen.getByText('Drop your resume here or choose a file')).toBeInTheDocument();
    expect(screen.queryByLabelText('Full name')).not.toBeInTheDocument();
  });
});

describe('ApplyPage job data for search engines', () => {
  const role = {
    ...JOB, description: 'Turn data into decisions.', created_at: '2026-12-01T09:00:00+00:00', work_mode: 'On-Site',
  };
  const jobData = () => document.querySelector('script[type="application/ld+json"]');
  const answer = (health, jobs = [role]) => vi.spyOn(api, 'get').mockImplementation(async (url) => (
    url === '/api/health' ? { data: health } : { data: { data: jobs } }
  ));

  it('publishes an open role with its own title', async () => {
    answer({ demo_mode: false });
    renderApply();

    await waitFor(() => expect(jobData()).not.toBeNull());
    expect(JSON.parse(jobData().textContent)).toMatchObject({ '@type': 'JobPosting', title: 'Data Analyst' });
    // Google wants the described content on the page itself.
    expect(screen.getByText('Turn data into decisions.')).toBeInTheDocument();
    expect(document.title).toBe('Data Analyst (On-Site) | HireSense');
    expect(document.head.querySelector('meta[name="robots"]')).toBeNull();
  });

  it('never offers a demo\'s made-up role or a closed role', async () => {
    answer({ demo_mode: true });
    const { unmount } = renderApply();
    // The title may still be the previous test's, so the tag is what shows this page is ready.
    await waitFor(() => expect(document.head.querySelector('meta[name="robots"]')).toHaveAttribute('content', 'noindex'));
    expect(document.title).toBe('Data Analyst (On-Site) | HireSense');
    expect(jobData()).toBeNull();
    unmount();

    answer({ demo_mode: false }, []);
    renderApply();
    await waitFor(() => expect(document.title).toBe('Role closed | HireSense'));
    expect(jobData()).toBeNull();
    expect(document.head.querySelector('meta[name="robots"]')).toHaveAttribute('content', 'noindex');
  });

  it('asks for made-up details in the demo only', async () => {
    answer({ demo_mode: true });
    const { unmount } = renderApply();
    expect(await screen.findByRole('note')).toHaveTextContent('Use a made-up name, email and resume');
    expect(screen.queryByText(/only to authorized hiring staff/)).not.toBeInTheDocument();
    unmount();

    answer({ demo_mode: false });
    renderApply();
    await waitFor(() => expect(jobData()).not.toBeNull());
    expect(screen.queryByRole('note')).not.toBeInTheDocument();
    expect(screen.getByText(/only to authorized hiring staff/)).toBeInTheDocument();
  });
});
