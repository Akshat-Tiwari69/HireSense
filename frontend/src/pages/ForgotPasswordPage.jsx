import { useState } from 'react';
import { KeyRound, Loader2, MailCheck } from 'lucide-react';
import { Link } from 'react-router-dom';

import PasswordPageLayout from '../components/auth/PasswordPageLayout';
import { Button } from '../components/ui/button';
import { Input } from '../components/ui/input';
import { Label } from '../components/ui/label';
import { api } from '../services/api';

const EMAIL_PATTERN = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

// Staff ask for a link that sets a new password. The answer is the same
// whether or not the address has an account (backend/password_routes.py).
const ForgotPasswordPage = () => {
  const [email, setEmail] = useState('');
  const [fieldError, setFieldError] = useState('');
  const [error, setError] = useState('');
  const [sending, setSending] = useState(false);
  const [sentTo, setSentTo] = useState('');

  const submit = async (event) => {
    event.preventDefault();
    const address = email.trim();
    if (!EMAIL_PATTERN.test(address)) {
      setFieldError('Enter a valid email address.');
      return;
    }
    setSending(true);
    setError('');
    try {
      await api.post('/api/auth/forgot-password', { email: address });
      setSentTo(address);
    } catch (requestError) {
      setError(requestError.response?.data?.message || 'Could not send the link. Try again in a moment.');
    } finally {
      setSending(false);
    }
  };

  if (sentTo) {
    return (
      <PasswordPageLayout icon={MailCheck} title="Check your email">
        <div role="status" className="rounded-lg border bg-card p-4 text-sm leading-6 text-muted-foreground">
          <p>
            If <span className="font-medium text-foreground">{sentTo}</span> belongs to a staff account, a link to
            choose a new password is on its way. It works once, for 30 minutes.
          </p>
          <p className="mt-3">Nothing there after a few minutes? Check your spam folder, or ask for another link.</p>
        </div>
        <div className="mt-6 flex flex-col gap-3 sm:flex-row">
          <Button asChild><Link to="/login">Back to sign in</Link></Button>
          <Button variant="outline" onClick={() => setSentTo('')}>Ask for another link</Button>
        </div>
      </PasswordPageLayout>
    );
  }

  return (
    <PasswordPageLayout
      icon={KeyRound}
      title="Forgot your password?"
      description="Enter the email address of your staff account, and we will email you a link to choose a new password."
    >
      {error && (
        <div role="alert" className="mb-5 rounded-lg border border-destructive/25 bg-destructive/5 px-4 py-3 text-sm text-destructive">
          {error}
        </div>
      )}
      <form onSubmit={submit} className="space-y-5" noValidate>
        <div className="space-y-2">
          <Label htmlFor="reset-email">Work email</Label>
          <Input
            id="reset-email"
            type="email"
            value={email}
            onChange={(event) => { setEmail(event.target.value); setFieldError(''); setError(''); }}
            placeholder="name@company.com"
            autoComplete="email"
            aria-invalid={Boolean(fieldError)}
            aria-describedby={fieldError ? 'reset-email-error' : undefined}
            autoFocus
          />
          {fieldError && <p id="reset-email-error" className="text-sm text-destructive">{fieldError}</p>}
        </div>
        <Button type="submit" size="lg" className="w-full" disabled={sending}>
          {sending ? <><Loader2 className="animate-spin" />Sending…</> : 'Email me a link'}
        </Button>
      </form>
      <p className="mt-7 text-center text-xs leading-5 text-muted-foreground">
        No longer have that mailbox? Ask your HireSense administrator to set a new password for you.
      </p>
    </PasswordPageLayout>
  );
};

export default ForgotPasswordPage;
