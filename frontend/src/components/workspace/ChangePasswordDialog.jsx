import { useState } from 'react';
import { Loader2 } from 'lucide-react';

import { useAuth } from '../../contexts/AuthContext';
import { useToast } from '../../hooks/use-toast';
import { newPasswordErrors } from '../../lib/passwords';
import { api } from '../../services/api';
import { sessionFromResponse } from '../../services/session';
import { Button } from '../ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '../ui/dialog';
import { Input } from '../ui/input';
import { Label } from '../ui/label';

const EMPTY = { current: '', password: '', confirmation: '' };

// A signed-in staff member changes their own password. The server answers with
// a new session for this tab; every other session of the account ends.
const ChangePasswordDialog = ({ open, onOpenChange }) => {
  const { signIn } = useAuth();
  const { toast } = useToast();
  const [form, setForm] = useState(EMPTY);
  const [errors, setErrors] = useState({});
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);

  const setOpen = (next) => {
    if (!next) {
      setForm(EMPTY);
      setErrors({});
      setError('');
    }
    onOpenChange(next);
  };

  const update = (key) => (event) => {
    setForm((current) => ({ ...current, [key]: event.target.value }));
    setErrors({});
    setError('');
  };

  const submit = async (event) => {
    event.preventDefault();
    const nextErrors = {
      ...(form.current ? {} : { current: 'Enter your current password.' }),
      ...newPasswordErrors(form.password, form.confirmation),
    };
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length) return;
    setSaving(true);
    setError('');
    try {
      const response = await api.post('/api/auth/change-password', {
        current_password: form.current,
        new_password: form.password,
      });
      signIn(sessionFromResponse(response));
      toast({ title: 'Password changed', description: 'Any other device signed in to your account was signed out.' });
      setOpen(false);
    } catch (requestError) {
      setError(requestError.response?.data?.message || 'Could not change the password. Try again in a moment.');
    } finally {
      setSaving(false);
    }
  };

  const field = (id, label, key, autoComplete) => (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="password"
        value={form[key]}
        onChange={update(key)}
        autoComplete={autoComplete}
        aria-invalid={Boolean(errors[key])}
        aria-describedby={errors[key] ? `${id}-error` : undefined}
      />
      {errors[key] && <p id={`${id}-error`} className="text-sm text-destructive">{errors[key]}</p>}
    </div>
  );

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogContent className="sm:max-w-md">
        <DialogHeader>
          <DialogTitle>Change your password</DialogTitle>
          <DialogDescription>
            Use 8 to 128 characters. You stay signed in here; any other device is signed out.
          </DialogDescription>
        </DialogHeader>
        <form onSubmit={submit} className="space-y-4" noValidate aria-label="Change your password">
          {error && (
            <div role="alert" className="rounded-lg border border-destructive/25 bg-destructive/5 px-4 py-3 text-sm text-destructive">
              {error}
            </div>
          )}
          {field('current-password', 'Current password', 'current', 'current-password')}
          {field('changed-password', 'New password', 'password', 'new-password')}
          {field('changed-password-again', 'Type the new password again', 'confirmation', 'new-password')}
          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button type="submit" disabled={saving}>
              {saving && <Loader2 className="animate-spin" />}
              Change password
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
};

export default ChangePasswordDialog;
