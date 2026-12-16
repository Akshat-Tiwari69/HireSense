import { describe, expect, it } from 'vitest';

import {
  candidateVideoText,
  iceSettingsAreFresh,
  normalizeIceSettings,
  peerRoute,
  requestIceSettings,
  routeFromStats,
  rtcConfiguration,
  summarizeConnections,
} from './proctoringVideo';

const RELAY = {
  urls: ['turn:turn.example.com:3478?transport=udp', 'turns:turn.example.com:443?transport=tcp'],
  username: '1767225600:hiresense-candidate-21',
  credential: 'HgVWF0NeLvly93vBQzYdEtHEd3Y=',
};
const ANSWER = {
  iceServers: [{ urls: ['stun:stun.example.com:3478'] }, RELAY],
  iceTransportPolicy: 'relay',
  expiresAt: 1_767_225_600,
  relay: true,
};

const fakeSocket = (respond) => {
  const sent = [];
  return {
    sent,
    timeout: (ms) => ({
      emit: (event, payload, callback) => {
        sent.push({ ms, event, payload });
        respond(callback);
      },
    }),
  };
};

describe('ICE settings from the server', () => {
  it('keeps what the browser needs', () => {
    expect(normalizeIceSettings({ ...ANSWER, iceServers: [...ANSWER.iceServers, { urls: 'stun:extra.example.com' }] }))
      .toEqual({
        ...ANSWER,
        iceServers: [...ANSWER.iceServers, { urls: ['stun:extra.example.com'] }],
      });
  });

  it('drops entries a browser would refuse', () => {
    const settings = normalizeIceSettings({
      iceServers: [
        { urls: ['https://turn.example.com'] },
        { urls: [] },
        'stun:stun.example.com',
        { urls: ['stun:ok.example.com'] },
      ],
      iceTransportPolicy: 'everything',
      expiresAt: 'soon',
    });

    expect(settings).toEqual({
      iceServers: [{ urls: ['stun:ok.example.com'] }],
      iceTransportPolicy: 'all',
      expiresAt: null,
      relay: false,
    });
  });

  it('treats a refusal or a malformed answer as no servers', () => {
    expect(normalizeIceSettings({ error: 'Too many requests' })).toMatchObject({
      iceServers: [], relay: false, error: 'Too many requests',
    });
    expect(normalizeIceSettings(null)).toMatchObject({ iceServers: [], error: 'invalid answer' });
  });

  it('asks over the socket with a timeout', async () => {
    const socket = fakeSocket((callback) => callback(null, ANSWER));

    await expect(requestIceSettings(socket, 21)).resolves.toEqual(ANSWER);
    expect(socket.sent).toEqual([{ ms: 8000, event: 'get_ice_servers', payload: { assessment_id: 21 } }]);
  });

  it('resolves with no servers when the server does not answer in time', async () => {
    const socket = fakeSocket((callback) => callback(new Error('operation has timed out')));

    await expect(requestIceSettings(socket, 21, 50)).resolves.toMatchObject({
      iceServers: [], iceTransportPolicy: 'all', error: 'timeout',
    });
  });

  it('renews credentials before they expire, and retries after a failure', () => {
    const now = ANSWER.expiresAt * 1000;
    expect(iceSettingsAreFresh(ANSWER, now - 11 * 60 * 1000)).toBe(true);
    expect(iceSettingsAreFresh(ANSWER, now - 9 * 60 * 1000)).toBe(false);
    expect(iceSettingsAreFresh({ ...ANSWER, expiresAt: null }, now)).toBe(true);
    expect(iceSettingsAreFresh({ iceServers: [], error: 'timeout', expiresAt: null }, now)).toBe(false);
    expect(iceSettingsAreFresh(null, now)).toBe(false);
  });

  it('becomes an RTCPeerConnection configuration', () => {
    expect(rtcConfiguration(ANSWER)).toEqual({
      iceServers: ANSWER.iceServers,
      iceTransportPolicy: 'relay',
    });
  });
});

describe('the route of a connected peer', () => {
  const candidates = (localType, remoteType) => [
    { id: 'L', type: 'local-candidate', candidateType: localType },
    { id: 'R', type: 'remote-candidate', candidateType: remoteType },
  ];

  it('reads the selected pair the way Chrome reports it', () => {
    const reports = [
      { id: 'T', type: 'transport', selectedCandidatePairId: 'P' },
      { id: 'P', type: 'candidate-pair', localCandidateId: 'L', remoteCandidateId: 'R', state: 'succeeded' },
      { id: 'X', type: 'candidate-pair', localCandidateId: 'L2', remoteCandidateId: 'R', state: 'failed' },
      ...candidates('relay', 'srflx'),
    ];

    expect(routeFromStats(reports)).toBe('relay');
  });

  it('reads the selected pair the way Firefox reports it', () => {
    const reports = [
      { id: 'P', type: 'candidate-pair', localCandidateId: 'L', remoteCandidateId: 'R', state: 'succeeded', selected: true },
      ...candidates('host', 'srflx'),
    ];

    expect(routeFromStats(reports)).toBe('direct');
  });

  it('counts a relay on the other side too', () => {
    const reports = [
      { id: 'P', type: 'candidate-pair', localCandidateId: 'L', remoteCandidateId: 'R', state: 'succeeded', nominated: true },
      ...candidates('srflx', 'relay'),
    ];

    expect(routeFromStats(reports)).toBe('relay');
  });

  it('says nothing without a selected pair', () => {
    expect(routeFromStats([])).toBeNull();
    expect(routeFromStats([{ id: 'P', type: 'candidate-pair', state: 'in-progress' }])).toBeNull();
  });

  it('never throws for a peer that is already gone', async () => {
    await expect(peerRoute({ getStats: () => { throw new TypeError('no pc'); } })).resolves.toBeNull();
    await expect(peerRoute({ getStats: (callback) => callback(new Error('closed')) })).resolves.toBeNull();
    const reports = [
      { id: 'P', type: 'candidate-pair', localCandidateId: 'L', remoteCandidateId: 'R', state: 'succeeded', selected: true },
      ...candidates('host', 'host'),
    ];
    await expect(peerRoute({ getStats: (callback) => callback(null, reports) })).resolves.toBe('direct');
  });
});

describe('the status of several viewers', () => {
  it('shows the best state and any relay', () => {
    expect(summarizeConnections([])).toEqual({ state: 'idle', route: null, viewers: 0 });
    expect(summarizeConnections([{ state: 'failed' }, { state: 'connecting' }]))
      .toEqual({ state: 'connecting', route: null, viewers: 2 });
    expect(summarizeConnections([
      { state: 'connected', route: 'direct' },
      { state: 'connected', route: 'relay' },
      { state: 'failed' },
    ])).toEqual({ state: 'connected', route: 'relay', viewers: 3 });
    expect(summarizeConnections([{ state: 'connected', route: null }]))
      .toEqual({ state: 'connected', route: null, viewers: 1 });
    expect(summarizeConnections([{ state: 'closed' }])).toEqual({ state: 'idle', route: null, viewers: 1 });
  });

  it('gives the candidate plain words', () => {
    expect(candidateVideoText({ state: 'idle' })).toBeNull();
    expect(candidateVideoText({ state: 'connecting' })).toBe('Staff are connecting to your camera.');
    expect(candidateVideoText({ state: 'connected', route: 'direct' })).toBe('Staff are viewing your camera live.');
    expect(candidateVideoText({ state: 'connected', route: 'relay' }))
      .toBe('Staff are viewing your camera live, through a relay server.');
    expect(candidateVideoText({ state: 'failed' })).toMatch(/does not affect your assessment/);
    expect(candidateVideoText(undefined)).toBeNull();
  });
});

describe('no relay secret in the bundle', () => {
  it('has no TURN credentials or servers in the source', async () => {
    const sources = import.meta.glob(['../**/*.{js,jsx}', '!../**/*.test.{js,jsx}'], {
      query: '?raw', import: 'default', eager: true,
    });
    expect(Object.keys(sources)).toEqual(expect.arrayContaining([
      '../hooks/useProctorStream.js',
      '../components/ProctorMonitor.jsx',
    ]));
    const offenders = Object.entries(sources)
      .filter(([, source]) => /\bturns?:[a-z0-9.-]+|stun\.l\.google\.com|credential:\s*['"]/i.test(source))
      .map(([path]) => path);

    expect(offenders).toEqual([]);
  });
});

