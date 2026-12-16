import { useEffect, useState } from 'react';
import { CheckCircle2, KeyRound, Loader2 } from 'lucide-react';
import { Link } from 'react-router-dom';

import PasswordPageLayout from '../components/auth/PasswordPageLayout';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { newPasswordErrors, resetTokenFromHash } from '../lib/passwords';
import { api } from '../services/api';

// The page an emailed reset link opens: /reset-password#token=… The token sits
// in the fragment, which never reaches the server's logs; the page takes it
// and removes it from the address bar at once.
const ResetPasswordPage = () => {
  const [token] = useState(() => resetTokenFromHash(window.location.hash));
  const [password, setPassword] = useState('');
  const [confirmation, setConfirmation] = useState('');
  const [errors, setErrors] = useState({});
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const [done, setDone] = useState(false);

  useEffect(() => {
    if (window.location.hash) {
      window.history.replaceState(null, document.title, '/reset-password');
    }
  }, []);

  const submit = async (event) => {
    event.preventDefault();
    const nextErrors = newPasswordErrors(password, confirmation);
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length) return;
    setSaving(true);
    setError('');
    try {
      await api.post('/api/auth/reset-password', { token, password });
      setDone(true);
    } catch (requestError) {
      setError(requestError.response?.data?.message || 'Could not change the password. Try again in a moment.');
    } finally {
      setSaving(false);
    }
  };

  if (!token) {
    return (
      <PasswordPageLayout
        icon={KeyRound}
        title="This link is incomplete"
        description="Open the link from the email again, or ask for a new one. Each link works once, for 30 minutes."
      >
        <Button asChild><Link to="/forgot-password">Ask for a new link</Link></Button>
      </PasswordPageLayout>
    );
  }

  if (done) {
    return (
      <PasswordPageLayout
        icon={CheckCircle2}
        title="Password changed"
        description="Sign in with your new password. Any other device signed in to your account was signed out."
      >
        <Button asChild><Link to="/login">Sign in</Link></Button>
      </PasswordPageLayout>
    );
  }

  const field = (id, label, value, setValue, key, autoComplete) => (
    <div className="space-y-2">
      <Label htmlFor={id}>{label}</Label>
      <Input
        id={id}
        type="password"
        value={value}
        onChange={(event) => { setValue(event.target.value); setErrors({}); setError(''); }}
        autoComplete={autoComplete}
        aria-invalid={Boolean(errors[key])}
        aria-describedby={errors[key] ? `${id}-error` : undefined}
      />
      {errors[key] && <p id={`${id}-error`} className="text-sm text-destructive">{errors[key]}</p>}
    </div>
  );

  return (
    <PasswordPageLayout
      icon={KeyRound}
      title="Choose a new password"
      description="Use 8 to 128 characters. Saving it signs your account out on every other device."
    >
      {error && (
        <div role="alert" className="mb-5 rounded-lg border border-destructive/25 bg-destructive/5 px-4 py-3 text-sm text-destructive">
          {error}
        </div>
      )}
      <form onSubmit={submit} className="space-y-5" noValidate>
        {field('new-password', 'New password', password, setPassword, 'password', 'new-password')}
        {field('confirm-password', 'Type it again', confirmation, setConfirmation, 'confirmation', 'new-password')}
        <Button type="submit" size="lg" className="w-full" disabled={saving}>
          {saving ? <><Loader2 className="animate-spin" />Saving…</> : 'Save the new password'}
        </Button>
      </form>
      <p className="mt-7 text-center text-xs leading-5 text-muted-foreground">
        Link expired or already used?{' '}
        <Link to="/forgot-password" className="font-medium text-primary underline-offset-2 hover:underline">Ask for a new one</Link>.
      </p>
    </PasswordPageLayout>
  );
};

export default ResetPasswordPage;
