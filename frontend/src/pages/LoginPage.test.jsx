import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import LoginPage from './LoginPage';
import { api } from '../services/api';

vi.mock('../services/api', () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));

const { auth, toast } = vi.hoisted(() => ({
  auth: { status: 'anonymous', user: null, signIn: () => {}, signOut: () => {} },
  toast: () => {},
}));

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => auth,
}));

vi.mock('../hooks/use-toast', () => ({
  useToast: () => ({ toast }),
}));

const renderLogin = () => render(
  <MemoryRouter initialEntries={['/login']}>
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/dashboard" element={<p>Hiring workspace</p>} />
      <Route path="/admin" element={<p>Admin workspace</p>} />
      <Route path="/proctor" element={<p>Proctor workspace</p>} />
    </Routes>
  </MemoryRouter>,
);

const session = (role) => ({
  data: { data: { access_token: 'token', user: { id: 4, name: 'Staff', role, sector_id: 2 } } },
});

describe('LoginPage workspaces', () => {
  beforeEach(() => {
    api.get.mockReset();
    api.post.mockReset();
    api.get.mockResolvedValue({ data: { demo_mode: true } });
  });

  it('signs in as the demo recruiter and opens the hiring workspace', async () => {
    api.post.mockResolvedValue(session('recruiter'));
    renderLogin();

    fireEvent.click(await screen.findByRole('button', { name: /Continue as Recruiter/ }));

    expect(await screen.findByText('Hiring workspace')).toBeInTheDocument();
    expect(api.post).toHaveBeenCalledWith('/api/auth/demo-login', { role: 'recruiter' });
  });

  it('says that the demo is shared and wiped every day', async () => {
    renderLogin();

    expect(await screen.findByText(/Every visitor shares this demo.*once a day/)).toBeInTheDocument();
  });

  it.each([
    ['sector_admin', 'Hiring workspace'],
    ['recruiter', 'Hiring workspace'],
    ['super_admin', 'Admin workspace'],
    ['proctor', 'Proctor workspace'],
  ])('sends a %s to their workspace after a password sign-in', async (role, workspace) => {
    api.post.mockResolvedValue(session(role));
    renderLogin();

    fireEvent.change(screen.getByLabelText('Work email'), { target: { value: 'staff@example.test' } });
    fireEvent.change(screen.getByLabelText('Password'), { target: { value: 'correct horse' } });
    fireEvent.submit(screen.getByLabelText('Work email').closest('form'));

    expect(await screen.findByText(workspace)).toBeInTheDocument();
  });
});

describe('LoginPage after a session ended', () => {
  it('says why the user is back here', () => {
    api.get.mockResolvedValue({ data: { demo_mode: false } });
    auth.notice = 'Your session expired. Please sign in again.';
    renderLogin();
    auth.notice = '';

    expect(screen.getByRole('status')).toHaveTextContent('Your session expired.');
  });
});

describe('LoginPage password help', () => {
  beforeEach(() => {
    api.get.mockReset();
    api.post.mockReset();
  });

  it('links to a password reset', async () => {
    api.get.mockResolvedValue({ data: { demo_mode: false } });
    renderLogin();

    expect(screen.getByRole('link', { name: 'Forgot password?' })).toHaveAttribute('href', '/forgot-password');
    await vi.waitFor(() => expect(api.get).toHaveBeenCalledWith('/api/health'));
  });

  it('leaves the link out of the demo, which sends no email', async () => {
    api.get.mockResolvedValue({ data: { demo_mode: true } });
    renderLogin();

    expect(await screen.findByRole('button', { name: /Continue as Admin/ })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'Forgot password?' })).not.toBeInTheDocument();
  });
});
