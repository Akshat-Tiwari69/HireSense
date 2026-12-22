import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { openVideoConnection } from './videoConnection';

let pc;

class FakeConnection {
  constructor(config) {
    if (config?.broken) throw new TypeError('bad settings');
    this.config = config;
    this.connectionState = 'new';
    this.localDescription = null;
    this.remoteDescription = null;
    this.tracks = [];
    this.candidates = [];
    this.close = vi.fn();
    pc = this;
  }

  addTrack(track, stream) { this.tracks.push([track, stream]); }

  async setLocalDescription() {
    this.localDescription = { type: this.remoteDescription ? 'answer' : 'offer', sdp: 'local' };
    // A browser can find a candidate before it reports that the description is set.
    this.onicecandidate({ candidate: { candidate: 'early', sdpMid: '0', sdpMLineIndex: 0, foundation: 'x' } });
  }

  async setRemoteDescription(description) {
    if (description.sdp === 'broken') throw new Error('bad SDP');
    this.remoteDescription = description;
  }

  async addIceCandidate(candidate) {
    this.candidates.push(candidate);
    throw new Error('unreachable');
  }

  async getStats() {
    return new Map([
      ['P', { id: 'P', type: 'candidate-pair', localCandidateId: 'L', remoteCandidateId: 'R', state: 'succeeded', nominated: true }],
      ['L', { id: 'L', type: 'local-candidate', candidateType: 'relay' }],
      ['R', { id: 'R', type: 'remote-candidate', candidateType: 'host' }],
    ]);
  }

  become(state) {
    this.connectionState = state;
    this.onconnectionstatechange();
  }
}

const settle = () => new Promise((resolve) => { setTimeout(resolve); });
const open = (options = {}) => {
  const calls = { onSignal: vi.fn(), onStream: vi.fn(), onConnect: vi.fn(), onLost: vi.fn() };
  return { ...calls, connection: openVideoConnection({ config: {}, ...calls, ...options }) };
};
const camera = { getTracks: () => ['video track'] };
const signals = (onSignal) => onSignal.mock.calls.map(([signal]) => signal);

beforeEach(() => vi.stubGlobal('RTCPeerConnection', FakeConnection));
afterEach(() => vi.unstubAllGlobals());

describe('openVideoConnection', () => {
  it('offers its stream, and sends the offer before any ICE candidate', async () => {
    const { onSignal } = open({ stream: camera });
    await settle();
    pc.onicecandidate({ candidate: { candidate: 'late', sdpMid: '0', sdpMLineIndex: 0 } });
    pc.onicecandidate({ candidate: null });

    expect(pc.tracks).toEqual([['video track', camera]]);
    expect(signals(onSignal)).toEqual([
      { type: 'offer', sdp: 'local' },
      { type: 'candidate', candidate: { candidate: 'early', sdpMid: '0', sdpMLineIndex: 0 } },
      { type: 'candidate', candidate: { candidate: 'late', sdpMid: '0', sdpMLineIndex: 0 } },
    ]);
  });

  it('answers an offer, and keeps ICE candidates that came first', async () => {
    const { connection, onSignal, onLost } = open();
    connection.signal({ type: 'candidate', candidate: { candidate: 'c1' } });
    expect(pc.candidates).toEqual([]);

    connection.signal({ type: 'offer', sdp: 'remote' });
    await settle();
    connection.signal({ type: 'candidate', candidate: { candidate: 'c2' } });
    await settle();

    expect(signals(onSignal)[0]).toEqual({ type: 'answer', sdp: 'local' });
    expect(pc.candidates).toEqual([{ candidate: 'c1' }, { candidate: 'c2' }]);
    // Neither could be used, which is not a failure of the connection.
    expect(onLost).not.toHaveBeenCalled();
  });

  it('reports the video, the connection and its route', async () => {
    const { connection, onStream, onConnect } = open();
    pc.ontrack({ streams: ['remote stream'] });
    pc.become('connecting');
    expect(onConnect).not.toHaveBeenCalled();
    pc.become('connected');

    expect(onStream).toHaveBeenCalledWith('remote stream');
    expect(onConnect).toHaveBeenCalledTimes(1);
    await expect(connection.route()).resolves.toBe('relay');
    pc.getStats = async () => { throw new Error('closed'); };
    await expect(connection.route()).resolves.toBeNull();
  });

  it('closes once and says so when the connection fails, not when it may recover', () => {
    const { onLost } = open();
    pc.become('disconnected');
    expect(onLost).not.toHaveBeenCalled();

    pc.become('failed');
    pc.become('failed');

    expect(onLost).toHaveBeenCalledTimes(1);
    expect(pc.close).toHaveBeenCalledTimes(1);
  });

  it('fails on a description the browser refuses', async () => {
    const { connection, onLost } = open();
    connection.signal({ type: 'offer', sdp: 'broken' });
    await settle();

    expect(onLost).toHaveBeenCalledTimes(1);
  });

  it('stays quiet once it is closed', async () => {
    const { connection, onSignal, onConnect, onLost } = open({ stream: camera });
    connection.close();
    await settle();
    pc.become('connected');
    pc.become('failed');
    connection.signal({ type: 'answer', sdp: 'remote' });

    expect(pc.close).toHaveBeenCalled();
    expect(pc.remoteDescription).toBeNull();
    for (const callback of [onSignal, onConnect, onLost]) expect(callback).not.toHaveBeenCalled();
  });

  it('fails instead of throwing when the browser cannot make a connection', async () => {
    const { connection, onLost } = open({ config: { broken: true } });
    connection.signal({ type: 'offer', sdp: 'remote' });
    await settle();

    expect(onLost).toHaveBeenCalledTimes(1);
    await expect(connection.route()).resolves.toBeNull();
  });
});
