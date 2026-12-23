// Live proctoring video (#74). The server hands out the ICE servers, with TURN
// credentials that expire, so no relay secret ever ships in this bundle.

const ICE_REQUEST_TIMEOUT_MS = 8000;
// Settings are fetched again when their credentials have less than this left.
const RENEW_BEFORE_MS = 10 * 60 * 1000;
// A failed video connection is tried again after these delays, then left.
export const RETRY_DELAYS_MS = [2000, 8000, 30000];
// A connection still not up after this long has failed. Browsers can wait
// forever when no relay answers, for example in relay-only mode.
export const CONNECT_TIMEOUT_MS = 30000;

// The browser reconnects a dropped socket by itself, but never one that the server
// refused, so that is asked again after these delays, the last one repeating.
const SOCKET_RETRY_DELAYS_MS = [2000, 5000, 10000, 20000, 30000];

/**
 * Connects a refused socket again. `refused` returns how many times in a row the
 * server has refused, or 0 when the browser is already retrying a lost network.
 */
export const createSocketRetry = (socket) => {
  let refusals = 0;
  let timer = null;
  return {
    refused: () => {
      if (socket.active) return 0;
      const delay = SOCKET_RETRY_DELAYS_MS[Math.min(refusals, SOCKET_RETRY_DELAYS_MS.length - 1)];
      refusals += 1;
      clearTimeout(timer);
      timer = setTimeout(() => socket.connect(), delay);
      return refusals;
    },
    connected: () => { refusals = 0; },
    stop: () => clearTimeout(timer),
  };
};

const ICE_URL = /^(?:stuns?|turns?):\S+$/;
const NO_ICE_SERVERS = Object.freeze({
  iceServers: [],
  iceTransportPolicy: 'all',
  expiresAt: null,
  relay: false,
});

const validServer = (server) => {
  if (!server || typeof server !== 'object') return null;
  const urls = typeof server.urls === 'string' ? [server.urls] : server.urls;
  if (!Array.isArray(urls) || !urls.length) return null;
  if (!urls.every((url) => typeof url === 'string' && ICE_URL.test(url))) return null;
  const clean = { urls: [...urls] };
  if (typeof server.username === 'string' && typeof server.credential === 'string') {
    clean.username = server.username;
    clean.credential = server.credential;
  }
  return clean;
};

/** The server's answer as RTCPeerConnection settings, or none when it is unusable. */
export const normalizeIceSettings = (reply) => {
  if (!reply || typeof reply !== 'object' || reply.error || !Array.isArray(reply.iceServers)) {
    return { ...NO_ICE_SERVERS, error: reply?.error || 'invalid answer' };
  }
  return {
    iceServers: reply.iceServers.map(validServer).filter(Boolean),
    iceTransportPolicy: reply.iceTransportPolicy === 'relay' ? 'relay' : 'all',
    expiresAt: Number.isFinite(reply.expiresAt) ? reply.expiresAt : null,
    relay: reply.relay === true,
  };
};

/** Ask over the proctoring socket; resolves (never rejects) with usable settings. */
export const requestIceSettings = (socket, assessmentId, timeoutMs = ICE_REQUEST_TIMEOUT_MS) => (
  new Promise((resolve) => {
    socket.timeout(timeoutMs).emit(
      'get_ice_servers',
      { assessment_id: assessmentId },
      (error, reply) => resolve(error ? { ...NO_ICE_SERVERS, error: 'timeout' } : normalizeIceSettings(reply)),
    );
  })
);

export const iceSettingsAreFresh = (settings, now = Date.now()) => Boolean(
  settings
  && !settings.error
  && (settings.expiresAt === null || settings.expiresAt * 1000 - now > RENEW_BEFORE_MS),
);

export const rtcConfiguration = (settings) => ({
  iceServers: settings.iceServers,
  iceTransportPolicy: settings.iceTransportPolicy,
});

/** 'relay' when the selected candidate pair goes through TURN, else 'direct'. */
export const routeFromStats = (reports) => {
  const byId = new Map(reports.map((report) => [report.id, report]));
  const transport = reports.find((report) => report.type === 'transport' && report.selectedCandidatePairId);
  const pair = (transport && byId.get(transport.selectedCandidatePairId))
    || reports.find((report) => (
      report.type === 'candidate-pair' && report.state === 'succeeded' && (report.selected || report.nominated)
    ));
  if (!pair) return null;
  const types = [byId.get(pair.localCandidateId), byId.get(pair.remoteCandidateId)]
    .map((candidate) => candidate?.candidateType);
  if (types.includes('relay')) return 'relay';
  return types.some(Boolean) ? 'direct' : null;
};

const STATE_ORDER = ['connected', 'connecting', 'failed'];

/** One status for several viewer connections: the best state wins. */
export const summarizeConnections = (connections) => {
  const states = connections.map((connection) => connection.state);
  const state = STATE_ORDER.find((candidate) => states.includes(candidate)) || 'idle';
  const connected = connections.filter((connection) => connection.state === 'connected');
  let route = null;
  if (connected.some((connection) => connection.route === 'relay')) route = 'relay';
  else if (connected.some((connection) => connection.route === 'direct')) route = 'direct';
  return { state, route, viewers: connections.length };
};

/** What the candidate is told about live viewing; null when nobody is watching. */
export const candidateVideoText = ({ state, route } = {}) => {
  if (state === 'connecting') return 'Staff are connecting to your camera.';
  if (state === 'connected') {
    return route === 'relay'
      ? 'Staff are viewing your camera live, through a relay server.'
      : 'Staff are viewing your camera live.';
  }
  if (state === 'failed') {
    return 'Live video to staff could not connect and will retry. This does not affect your assessment.';
  }
  return null;
};
