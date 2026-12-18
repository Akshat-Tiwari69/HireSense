import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import ForgotPasswordPage from './ForgotPasswordPage';
import { api } from '../services/api';

vi.mock('../services/api', () => ({ api: { post: vi.fn() } }));

const renderPage = () => render(
  <MemoryRouter initialEntries={['/forgot-password']}>
    <Routes>
      <Route path="/forgot-password" element={<ForgotPasswordPage />} />
    </Routes>
  </MemoryRouter>,
);

const ask = (address) => {
  fireEvent.change(screen.getByLabelText('Work email'), { target: { value: address } });
  fireEvent.click(screen.getByRole('button', { name: 'Email me a link' }));
};

describe('ForgotPasswordPage', () => {
  beforeEach(() => {
    api.post.mockReset();
  });

  it('needs a valid address before asking', () => {
    renderPage();
    ask('not an address');

    expect(screen.getByText('Enter a valid email address.')).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('gives the same confirmation for any address, and can ask again', async () => {
    api.post.mockResolvedValue({ data: { status: 'success' } });
    renderPage();
    ask('  rhea@example.com ');

    expect(await screen.findByRole('heading', { name: 'Check your email' })).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith('/api/auth/forgot-password', { email: 'rhea@example.com' });
    expect(screen.getByRole('status')).toHaveTextContent(
      'If rhea@example.com belongs to a staff account, a link to choose a new password is on its way. It works once, for 30 minutes.',
    );

    expect(screen.getByRole('link', { name: 'Back to sign in' })).toHaveAttribute('href', '/login');

    fireEvent.click(screen.getByRole('button', { name: 'Ask for another link' }));
    expect(screen.getByRole('button', { name: 'Email me a link' })).toBeInTheDocument();
  });

  it('says why when the server refuses, as the demo does', async () => {
    api.post.mockRejectedValue({
      response: { status: 403, data: { message: 'Password reset is off in the demo, because the demo sends no email.' } },
    });
    renderPage();
    ask('rhea@example.com');

    expect(await screen.findByRole('alert')).toHaveTextContent('Password reset is off in the demo');
    expect(screen.queryByRole('heading', { name: 'Check your email' })).not.toBeInTheDocument();
  });
});
