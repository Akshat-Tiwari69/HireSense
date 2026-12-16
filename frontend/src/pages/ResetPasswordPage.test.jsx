import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ResetPasswordPage from './ResetPasswordPage';
import { api } from '../services/api';

vi.mock('../services/api', () => ({ api: { post: vi.fn() } }));

const TOKEN = 'eyJ1c2VyIjo3fQ.Z1xYzA.abcdefghij-_0123456789';

const renderPage = () => render(
  <MemoryRouter initialEntries={['/reset-password']}>
    <Routes>
      <Route path="/reset-password" element={<ResetPasswordPage />} />
      <Route path="/forgot-password" element={<p>Ask for a link</p>} />
      <Route path="/login" element={<p>Sign in page</p>} />
    </Routes>
  </MemoryRouter>,
);

const choose = (password, again = password) => {
  fireEvent.change(screen.getByLabelText('New password'), { target: { value: password } });
  fireEvent.change(screen.getByLabelText('Type it again'), { target: { value: again } });
  fireEvent.click(screen.getByRole('button', { name: 'Save the new password' }));
};

describe('ResetPasswordPage', () => {
  beforeEach(() => {
    api.post.mockReset();
    window.history.replaceState(null, '', `/reset-password#token=${TOKEN}`);
  });

  afterEach(() => {
    window.history.replaceState(null, '', '/');
  });

  it('takes the token from the link and clears it from the address bar', () => {
    renderPage();

    expect(screen.getByRole('heading', { name: 'Choose a new password' })).toBeInTheDocument();
    expect(window.location.hash).toBe('');
    expect(window.location.pathname).toBe('/reset-password');
  });

  it('checks the new password before sending it', () => {
    renderPage();
    choose('short');
    expect(screen.getByText('Use 8 to 128 characters.')).toBeInTheDocument();

    choose('long-enough-1', 'long-enough-2');
    expect(screen.getByText('The two passwords are different.')).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('saves the new password and sends the person to sign in', async () => {
    api.post.mockResolvedValue({ data: { status: 'success' } });
    renderPage();
    choose('long-enough-1');

    expect(await screen.findByRole('heading', { name: 'Password changed' })).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith('/api/auth/reset-password', { token: TOKEN, password: 'long-enough-1' });
    fireEvent.click(screen.getByRole('link', { name: 'Sign in' }));
    expect(screen.getByText('Sign in page')).toBeInTheDocument();
  });

  it('explains a used or expired link and offers a new one', async () => {
    api.post.mockRejectedValue({
      response: { status: 400, data: { message: 'This reset link is invalid or has expired. Ask for a new one.' } },
    });
    renderPage();
    choose('long-enough-1');

    expect(await screen.findByRole('alert')).toHaveTextContent('This reset link is invalid or has expired.');
    fireEvent.click(screen.getByRole('link', { name: 'Ask for a new one' }));
    expect(screen.getByText('Ask for a link')).toBeInTheDocument();
  });

  it('says so when the link has no token', () => {
    window.history.replaceState(null, '', '/reset-password');
    renderPage();

    expect(screen.getByRole('heading', { name: 'This link is incomplete' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Ask for a new link' })).toHaveAttribute('href', '/forgot-password');
  });
});
