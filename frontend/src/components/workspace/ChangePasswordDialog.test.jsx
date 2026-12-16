import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import ChangePasswordDialog from './ChangePasswordDialog';
import { api } from '../../services/api';

vi.mock('../../services/api', () => ({ api: { post: vi.fn() } }));

const { auth, toast } = vi.hoisted(() => ({ auth: { signIn: vi.fn() }, toast: vi.fn() }));
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => auth }));
vi.mock('../../hooks/use-toast', () => ({ useToast: () => ({ toast }) }));

const USER = { id: 7, email: 'rhea@example.com', role: 'interviewer', name: 'Rhea', sector_id: null };

const renderDialog = () => {
  const onOpenChange = vi.fn();
  render(<ChangePasswordDialog open onOpenChange={onOpenChange} />);
  return onOpenChange;
};

const fill = (current, password, again = password) => {
  fireEvent.change(screen.getByLabelText('Current password'), { target: { value: current } });
  fireEvent.change(screen.getByLabelText('New password'), { target: { value: password } });
  fireEvent.change(screen.getByLabelText('Type the new password again'), { target: { value: again } });
  fireEvent.click(screen.getByRole('button', { name: 'Change password' }));
};

describe('ChangePasswordDialog', () => {
  beforeEach(() => {
    api.post.mockReset();
    auth.signIn.mockReset();
    toast.mockReset();
  });

  it('checks every field before asking the server', () => {
    renderDialog();
    fill('', 'short');

    expect(screen.getByText('Enter your current password.')).toBeInTheDocument();
    expect(screen.getByText('Use 8 to 128 characters.')).toBeInTheDocument();
    expect(api.post).not.toHaveBeenCalled();
  });

  it('keeps this tab signed in with the new session and closes', async () => {
    api.post.mockResolvedValue({ data: { data: { access_token: 'new-session', user: USER } } });
    const onOpenChange = renderDialog();
    fill('old-password-1', 'new-password-1');

    await waitFor(() => expect(onOpenChange).toHaveBeenCalledWith(false));
    expect(api.post).toHaveBeenCalledWith('/api/auth/change-password', {
      current_password: 'old-password-1', new_password: 'new-password-1',
    });
    expect(auth.signIn).toHaveBeenCalledWith({ token: 'new-session', user: USER });
    expect(toast).toHaveBeenCalledWith({
      title: 'Password changed', description: 'Any other device signed in to your account was signed out.',
    });
  });

  it('shows why the server refused and stays open', async () => {
    api.post.mockRejectedValue({ response: { status: 400, data: { message: 'Your current password is not right.' } } });
    const onOpenChange = renderDialog();
    fill('wrong-password', 'new-password-1');

    expect(await screen.findByRole('alert')).toHaveTextContent('Your current password is not right.');
    expect(auth.signIn).not.toHaveBeenCalled();
    expect(onOpenChange).not.toHaveBeenCalled();
  });
});
