import { useCallback, useEffect, useRef, useState } from 'react';

import { api } from '../services/api';
import { getStaffSession, sessionFromResponse } from '../services/session';

const MINUTE = 60_000;
export const WARNING_MS = 2 * MINUTE;
// Someone who did something this recently is working, not away.
const ACTIVE_MS = 5 * MINUTE;
const RETRY_MS = 15_000;
const ACTIVITY_EVENTS = ['pointerdown', 'keydown', 'wheel'];

/**
 * Keeps a staff session alive while its user is active, and warns before it ends.
 *
 * In the second half of the token's life, recent activity renews it unnoticed.
 * Without any, `secondsLeft` counts down the last two minutes and the user
 * decides. `canStay` is false once the session has reached its longest length:
 * then only signing in again helps.
 */
export const useSessionRenewal = ({ session, onRenewed, onExpired }) => {
  const [secondsLeft, setSecondsLeft] = useState(null);
  const lastActivity = useRef(Date.now());
  const warning = useRef(false);
  const dismissedToken = useRef(null);
  const retryAt = useRef(0);
  const renewing = useRef(false);

  const { token, renewedAt, expiresAt, endsAt } = session ?? {};
  const canStay = endsAt > expiresAt + 1000;

  const renew = useCallback(async () => {
    if (renewing.current) return;
    renewing.current = true;
    retryAt.current = Date.now() + RETRY_MS;
    try {
      const renewed = sessionFromResponse(await api.post('/api/auth/refresh'));
      // Signed out, or signed in as someone else, while waiting for the answer.
      if (getStaffSession()?.token === token) onRenewed(renewed);
    } catch {
      // A refused token has already ended the session; anything else is tried again.
    } finally {
      renewing.current = false;
    }
  }, [onRenewed, token]);

  useEffect(() => {
    const onActivity = () => { lastActivity.current = Date.now(); };
    for (const name of ACTIVITY_EVENTS) window.addEventListener(name, onActivity, { capture: true, passive: true });
    return () => {
      for (const name of ACTIVITY_EVENTS) window.removeEventListener(name, onActivity, { capture: true });
    };
  }, []);

  useEffect(() => {
    warning.current = false;
    retryAt.current = 0;
    setSecondsLeft(null);
    if (!token || !expiresAt) return undefined;

    const tick = () => {
      const now = Date.now();
      const left = expiresAt - now;
      if (left <= 0) {
        onExpired('token_expired');
        return;
      }
      const active = now - lastActivity.current < ACTIVE_MS;
      if (canStay && active && !warning.current && left <= (expiresAt - renewedAt) / 2) {
        if (now >= retryAt.current) renew();
        // A renewal that keeps failing must not end in a surprise.
        if (left > WARNING_MS / 2) return;
      }
      if (left <= WARNING_MS && dismissedToken.current !== token) {
        warning.current = true;
        setSecondsLeft(Math.ceil(left / 1000));
      }
    };
    tick();
    const timer = window.setInterval(tick, 1000);
    // Timers sleep with the computer; look again as soon as the page is back.
    document.addEventListener('visibilitychange', tick);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', tick);
    };
  }, [canStay, expiresAt, onExpired, renew, renewedAt, token]);

  const dismiss = useCallback(() => {
    dismissedToken.current = token;
    warning.current = false;
    setSecondsLeft(null);
  }, [token]);

  return { secondsLeft, canStay, onStay: canStay ? renew : dismiss };
};
