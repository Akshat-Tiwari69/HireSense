// Asks the server for this page's headers every 15 seconds while the tab is in
// front, and once when it is left, so the web server's access log shows how long
// a visit lasted. Sends no other data: only the path, never the query or hash
// (an assessment link's token lives there), and no cookies.
export const STAY_INTERVAL_MS = 15000;

const ping = () => {
  fetch(window.location.pathname, {
    method: 'HEAD', cache: 'no-store', credentials: 'omit', keepalive: true,
  }).catch(() => {});
};

/** Start the timer. Returns a function that stops it. */
export function startStayTimer() {
  const timer = setInterval(() => { if (!document.hidden) ping(); }, STAY_INTERVAL_MS);
  const onVisibility = () => { if (document.hidden) ping(); };
  document.addEventListener('visibilitychange', onVisibility);
  return () => {
    clearInterval(timer);
    document.removeEventListener('visibilitychange', onVisibility);
  };
}
