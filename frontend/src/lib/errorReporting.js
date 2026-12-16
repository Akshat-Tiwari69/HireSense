import { API_BASE_URL } from '../services/api';

// Browser errors go to the backend, which logs them and forwards them to error
// tracking when that is set up. Only the error, its stack and the page's path
// are sent: never the query or hash (an assessment link's token lives there),
// and email addresses and tokens are removed here and again on the server.
const REPORT_PATH = '/api/client-errors';
const MAX_REPORTS_PER_PAGE = 5;
const LIMITS = { name: 100, message: 1000, stack: 8000, component_stack: 4000 };

const EMAIL = /[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}/g;
const JWT = /\beyJ[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]{4,}\.[A-Za-z0-9_-]*/g;
// Long runs that mix letters and digits: tokens and keys. (No lookbehind, which
// older Safari cannot parse.)
const LONG_TOKEN = /(^|[^A-Za-z0-9_-])(?=[A-Za-z0-9_-]*\d)(?=[A-Za-z0-9_-]*[A-Za-z])[A-Za-z0-9_-]{32,}/g;
const URL_QUERY = /(https?:\/\/[^\s?#'"]+)[?#][^\s'"]*/g;
const EXTENSION_FRAME = /(?:chrome|moz|safari(?:-web)?)-extension:\/\//;

let enabled = Boolean(import.meta.env.PROD);
let sent = 0;
const reported = new Set();

export function scrubText(value) {
  if (typeof value !== 'string') return '';
  return value
    .replace(URL_QUERY, '$1')
    .replace(JWT, '[jwt]')
    .replace(EMAIL, '[email]')
    .replace(LONG_TOKEN, '$1[token]');
}

function shouldIgnore(error, message) {
  if (!message || /^Script error\.?$/.test(message)) return true; // another origin's script: no details
  if (/ResizeObserver loop/.test(message)) return true; // harmless layout warning
  if (error?.isAxiosError) return true; // API failures are shown on the page and logged by the server
  if (error?.name === 'AbortError' || error?.name === 'CanceledError') return true;
  return EXTENSION_FRAME.test(String(error?.stack || ''));
}

function send(body) {
  const url = `${API_BASE_URL}${REPORT_PATH}`;
  try {
    if (typeof navigator?.sendBeacon === 'function'
      && navigator.sendBeacon(url, new Blob([body], { type: 'application/json' }))) {
      return;
    }
  } catch {
    // Fall back to fetch below.
  }
  if (typeof fetch === 'function') {
    fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body,
      keepalive: true,
      credentials: 'omit',
    }).catch(() => {});
  }
}

/** Report one error to the server; returns whether a report was sent. */
export function reportError(error, { kind = 'error', componentStack = '' } = {}) {
  if (!enabled) return false;
  try {
    const name = String(error?.name || 'Error');
    const message = typeof error === 'string' ? error : String(error?.message || '');
    if (shouldIgnore(error, message)) return false;
    const stack = String(error?.stack || '');
    const fingerprint = [name, message, ...stack.split('\n').slice(0, 3)].join('|');
    if (reported.has(fingerprint) || sent >= MAX_REPORTS_PER_PAGE) return false;
    reported.add(fingerprint);
    sent += 1;
    send(JSON.stringify({
      kind,
      name: scrubText(name).slice(0, LIMITS.name),
      message: scrubText(message).slice(0, LIMITS.message),
      stack: scrubText(stack).slice(0, LIMITS.stack),
      component_stack: scrubText(String(componentStack || '')).slice(0, LIMITS.component_stack),
      path: window.location.pathname,
    }));
    return true;
  } catch {
    return false;
  }
}

/** Report uncaught errors and unhandled promise rejections. Returns an uninstaller. */
export function installErrorReporting(target = window) {
  const onError = (event) => reportError(event?.error || event?.message, { kind: 'error' });
  const onRejection = (event) => reportError(event?.reason, { kind: 'unhandledrejection' });
  target.addEventListener('error', onError);
  target.addEventListener('unhandledrejection', onRejection);
  return () => {
    target.removeEventListener('error', onError);
    target.removeEventListener('unhandledrejection', onRejection);
  };
}

export function configureErrorReporting({ enabled: on } = {}) {
  enabled = Boolean(on);
  sent = 0;
  reported.clear();
}
