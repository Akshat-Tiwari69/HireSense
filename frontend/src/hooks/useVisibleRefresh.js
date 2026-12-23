import { useEffect, useRef } from 'react';

const REFRESH_INTERVAL_MS = 30000;

/** Calls `refresh` every 30 seconds while the page is visible, and when it becomes visible. */
export const useVisibleRefresh = (refresh, enabled = true) => {
  const refreshRef = useRef(refresh);
  useEffect(() => { refreshRef.current = refresh; }, [refresh]);

  useEffect(() => {
    if (!enabled) return undefined;
    const refreshWhenVisible = () => {
      if (document.visibilityState === 'visible') refreshRef.current();
    };
    const timer = window.setInterval(refreshWhenVisible, REFRESH_INTERVAL_MS);
    document.addEventListener('visibilitychange', refreshWhenVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', refreshWhenVisible);
    };
  }, [enabled]);
};
