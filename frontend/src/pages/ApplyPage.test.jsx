import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { PRIVACY_NOTICE_VERSION } from '../lib/privacy';
import { api } from '../services/api';
import ApplyPage from './ApplyPage';

const JOB = { id: 7, title: 'Data Analyst' };

const renderApply = () => render(
  <MemoryRouter initialEntries={['/apply/7']}>
    <Routes><Route path="/apply/:jobId" element={<ApplyPage />} /></Routes>
  </MemoryRouter>,
);

const fillForm = async () => {
  await screen.findByRole('combobox', { name: 'Open role' });
  fireEvent.change(screen.getByLabelText('Full name'), { target: { value: 'Meera Iyer' } });
  fireEvent.change(screen.getByLabelText('Email address'), { target: { value: 'meera@example.com' } });
  const resume = new File(['%PDF-1.7'], 'resume.pdf', { type: 'application/pdf' });
  fireEvent.change(screen.getByLabelText('Resume file'), { target: { files: [resume] } });
};

afterEach(() => {
  vi.restoreAllMocks();
});

describe('ApplyPage consent', () => {
  it('asks for agreement to the privacy notice before sending anything', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({ data: { data: [JOB] } });
    const post = vi.spyOn(api, 'post');
    renderApply();
    await fillForm();

    fireEvent.click(screen.getByRole('button', { name: /Submit application/ }));

    expect(await screen.findByText('Agree to the candidate privacy notice to apply.')).toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: /candidate privacy notice/ })).toHaveAttribute('aria-invalid', 'true');
    expect(post).not.toHaveBeenCalled();
  });

  it('sends the notice version the applicant agreed to with the application', async () => {
    vi.spyOn(api, 'get').mockResolvedValue({ data: { data: [JOB] } });
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { data: { selected_job: JOB } } });
    vi.spyOn(window, 'scrollTo').mockImplementation(() => {});
    renderApply();
    await fillForm();

    fireEvent.click(screen.getByRole('checkbox', { name: /candidate privacy notice/ }));
    fireEvent.click(screen.getByRole('button', { name: /Submit application/ }));

    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    const [url, form] = post.mock.calls[0];
    expect(url).toBe('/api/resume/upload');
    expect(form.get('privacy_notice_version')).toBe(PRIVACY_NOTICE_VERSION);
    expect(form.get('job_id')).toBe('7');
    expect(await screen.findByText('Thank you, Meera Iyer.')).toBeInTheDocument();
  });
});
