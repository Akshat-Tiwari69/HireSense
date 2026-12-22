import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from 'react';

import SessionExpiryDialog from '../components/workspace/SessionExpiryDialog';
import { useSessionRenewal } from '../hooks/useSessionRenewal';
import { api } from '../services/api';
import {
  clearLegacyPersistentSession,
  clearStaffSession,
  getStaffSession,
  saveStaffSession,
  sessionTimes,
} from '../services/session';

const AuthContext = createContext(null);

// Why a session ended, by the server's 401 code.
const EXPIRED = 'Your session expired. Please sign in again.';
const NOTICES = {
  token_expired: EXPIRED,
  session_ended: 'Your session ended or your account changed. Please sign in again.',
  unverified: 'We could not check your session. Please sign in again.',
};

export const AuthProvider = ({ children }) => {
  const [initialSession] = useState(() => getStaffSession());
  const [session, setSession] = useState(initialSession);
  const [status, setStatus] = useState(initialSession ? 'checking' : 'anonymous');
  // Shown on the sign-in page after a session ended by itself.
  const [notice, setNotice] = useState('');

  const forget = useCallback(() => {
    clearStaffSession();
    setSession(null);
    setStatus('anonymous');
  }, []);

  const endSession = useCallback((code) => {
    forget();
    // The first reason is the real one.
    setNotice((current) => current || NOTICES[code] || EXPIRED);
  }, [forget]);

  const signOut = useCallback(() => {
    const token = getStaffSession()?.token;
    forget();
    setNotice('');
    if (token) {
      // The browser has already forgotten the token, so a failure here only
      // means that the server waits for it to expire.
      api.post('/api/auth/logout', null, { headers: { Authorization: `Bearer ${token}` } })
        .catch(() => {});
    }
  }, [forget]);

  const signIn = useCallback((nextSession) => {
    const saved = saveStaffSession(nextSession);
    setSession(saved);
    setStatus('authenticated');
    setNotice('');
    return saved;
  }, []);

  useEffect(() => {
    clearLegacyPersistentSession();

    const onExpired = (event) => endSession(event.detail);
    window.addEventListener('hiresense:session-expired', onExpired);
    return () => window.removeEventListener('hiresense:session-expired', onExpired);
  }, [endSession]);

  useEffect(() => {
    if (!session?.token || status !== 'checking') return undefined;

    let active = true;
    api.get('/api/auth/verify')
      .then(({ data }) => {
        if (!active) return;
        const verified = data?.data;
        const nextSession = saveStaffSession({
          ...sessionTimes(verified),
          token: session.token,
          user: {
            ...session.user,
            id: verified?.user_id ?? session.user.id,
            role: verified?.role,
            name: verified?.name ?? session.user.name,
          },
        });
        setSession(nextSession);
        setStatus('authenticated');
      })
      .catch(() => {
        if (active) endSession('unverified');
      });

    return () => {
      active = false;
    };
  }, [endSession, session, status]);

  const expiry = useSessionRenewal({
    session: status === 'authenticated' ? session : null,
    onRenewed: signIn,
    onExpired: endSession,
  });

  const value = useMemo(() => ({
    notice,
    session,
    status,
    token: session?.token ?? null,
    user: session?.user ?? null,
    signIn,
    signOut,
  }), [notice, session, signIn, signOut, status]);

  return (
    <AuthContext.Provider value={value}>
      {children}
      <SessionExpiryDialog {...expiry} onSignOut={signOut} />
    </AuthContext.Provider>
  );
};

export const useAuth = () => {
  const context = useContext(AuthContext);
  if (!context) {
    throw new Error('useAuth must be used inside AuthProvider');
  }
  return context;
};
