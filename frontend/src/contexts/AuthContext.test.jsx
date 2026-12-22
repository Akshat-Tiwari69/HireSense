import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api } from '../services/api';
import { getStaffSession, saveStaffSession } from '../services/session';
import { AuthProvider, useAuth } from './AuthContext';

vi.mock('../services/api', () => ({
  api: { get: vi.fn(), post: vi.fn() },
}));

const Probe = () => {
  const { notice, signOut, status, user } = useAuth();
  return (
    <>
      <div>{`${status}:${user?.name || 'none'}`}</div>
      <p data-testid="notice">{notice}</p>
      <button type="button" onClick={signOut}>Leave</button>
    </>
  );
};

beforeEach(() => {
  api.get.mockReset();
  api.post.mockReset();
});

describe('AuthProvider', () => {
  it('verifies a stored tab session before authenticating it', async () => {
    saveStaffSession({
      token: 'staff-token',
      user: { id: 3, role: 'interviewer', name: 'Stored Name' },
    });
    api.get.mockResolvedValue({
      data: {
        data: { user_id: 3, role: 'interviewer', name: 'Verified Name' },
      },
    });

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    expect(screen.getByText('checking:Stored Name')).toBeInTheDocument();
    expect(await screen.findByText('authenticated:Verified Name')).toBeInTheDocument();
    expect(api.get).toHaveBeenCalledWith('/api/auth/verify');
  });

  it('fails closed when server verification rejects a stored token', async () => {
    saveStaffSession({
      token: 'expired-token',
      user: { id: 3, role: 'admin', name: 'Old Admin' },
    });
    api.get.mockRejectedValue(new Error('expired'));

    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    expect(await screen.findByText('anonymous:none')).toBeInTheDocument();
    await waitFor(() => expect(getStaffSession()).toBeNull());
  });

  it('starts anonymous without making a verification request', () => {
    render(
      <AuthProvider>
        <Probe />
      </AuthProvider>,
    );

    expect(screen.getByText('anonymous:none')).toBeInTheDocument();
    expect(api.get).not.toHaveBeenCalled();
  });
});

const MINUTE = 60_000;
const user = { id: 3, role: 'interviewer', name: 'Ivy', email: '', sector_id: null };
const answer = (token, expiresIn = 3600, endsIn = 12 * 3600) => ({
  data: { data: { access_token: token, user, expires_in: expiresIn, session_ends_in: endsIn } },
});

describe('a session that is about to expire', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    api.post.mockImplementation(async () => answer('second-token'));
  });

  afterEach(() => { vi.useRealTimers(); });

  const start = async ({ expiresIn = 3600, endsIn = 12 * 3600 } = {}) => {
    saveStaffSession({ token: 'first-token', user });
    api.get.mockResolvedValue({ data: { data: {
      user_id: 3, role: 'interviewer', name: 'Ivy', expires_in: expiresIn, session_ends_in: endsIn,
    } } });
    render(<AuthProvider><Probe /></AuthProvider>);
    await act(async () => { await vi.advanceTimersByTimeAsync(0); });
    expect(screen.getByText('authenticated:Ivy')).toBeInTheDocument();
  };
  // In short steps, because React shows a renewed session only after each one.
  const wait = async (ms) => {
    for (let left = ms; left >= 0; left -= 10_000) {
      await act(async () => { await vi.advanceTimersByTimeAsync(Math.min(left, 10_000)); });
    }
  };

  it('is renewed unnoticed while the user works', async () => {
    await start();
    // Three hours of work: something happens every 4 minutes.
    for (let minutes = 0; minutes < 180; minutes += 4) {
      fireEvent.keyDown(document.body, { key: 'a' });
      await wait(4 * MINUTE);
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    }

    expect(screen.getByText('authenticated:Ivy')).toBeInTheDocument();
    expect(getStaffSession().token).toBe('second-token');
    // About every half hour, not on every action.
    expect(api.post.mock.calls.length).toBeLessThanOrEqual(6);
    expect(api.post).toHaveBeenCalledWith('/api/auth/refresh');
  });

  it('asks an idle user two minutes before the end, and stays on request', async () => {
    await start();
    await wait(57 * MINUTE);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    await wait(MINUTE);

    expect(screen.getByRole('dialog', { name: 'Are you still there?' })).toHaveTextContent('2:00');
    await wait(30_000);
    expect(screen.getByRole('dialog')).toHaveTextContent('1:30');
    expect(api.post).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole('button', { name: 'Stay signed in' }));
    await wait(0);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(getStaffSession().token).toBe('second-token');
  });

  it('ends an idle session with a message for the sign-in page', async () => {
    await start();
    await wait(60 * MINUTE);

    expect(screen.getByText('anonymous:none')).toBeInTheDocument();
    expect(screen.getByTestId('notice')).toHaveTextContent('Your session expired. Please sign in again.');
    expect(getStaffSession()).toBeNull();
  });

  it('warns once when the session has reached its longest length', async () => {
    await start({ expiresIn: 600, endsIn: 600 });
    fireEvent.pointerDown(document.body);
    await wait(8 * MINUTE);

    expect(screen.getByRole('dialog', { name: 'Your session is about to end' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Keep working' }));
    await wait(5000);
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('keeps trying to renew, and still warns when that fails', async () => {
    api.post.mockRejectedValue(new Error('offline'));
    await start();
    for (let minutes = 0; minutes < 59; minutes += 1) {
      fireEvent.keyDown(document.body, { key: 'a' });
      await wait(MINUTE);
    }
    await wait(1000);

    expect(api.post.mock.calls.length).toBeGreaterThan(10);
    expect(screen.getByRole('dialog')).toBeInTheDocument();
  });

  it('ends the session on the server when the user signs out', async () => {
    await start();
    fireEvent.click(screen.getByRole('button', { name: 'Leave' }));

    expect(screen.getByText('anonymous:none')).toBeInTheDocument();
    expect(screen.getByTestId('notice')).toBeEmptyDOMElement();
    expect(api.post).toHaveBeenCalledWith('/api/auth/logout', null, {
      headers: { Authorization: 'Bearer first-token' },
    });
  });
});
