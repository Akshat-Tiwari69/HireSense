import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { PRIVACY_NOTICE_VERSION } from '../lib/privacy';
import { api } from '../services/api';
import LegalPage from './LegalPage';

const renderNotice = (document = 'privacy') => render(
  <MemoryRouter><LegalPage document={document} /></MemoryRouter>,
);

afterEach(() => {
  vi.restoreAllMocks();
});

describe('LegalPage', () => {
  it('states the version and the retention periods this deployment uses', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({
      data: { data: { notice_version: PRIVACY_NOTICE_VERSION, retention: { evidence_days: 90, resume_days: 365 } } },
    });
    renderNotice();

    expect(await screen.findByText(/Screenshots taken during a proctored assessment are deleted 90 days after the hiring decision/))
      .toHaveTextContent('Resume files are deleted 1 year after the application last changes.');
    expect(get).toHaveBeenCalledWith('/api/privacy');
    expect(screen.getByText(new RegExp(`version ${PRIVACY_NOTICE_VERSION}`))).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Copies and erasure' })).toBeInTheDocument();
  });

  it('falls back to a general statement when the periods cannot load', async () => {
    vi.spyOn(api, 'get').mockRejectedValue(new Error('offline'));
    renderNotice();

    expect(await screen.findByText('Retention periods are set by the organization running this deployment.'))
      .toBeInTheDocument();
  });

  it('does not ask for retention periods on the terms page', () => {
    const get = vi.spyOn(api, 'get');
    renderNotice('terms');

    expect(screen.getByRole('heading', { level: 1, name: 'Platform terms' })).toBeInTheDocument();
    expect(get).not.toHaveBeenCalled();
  });
});
