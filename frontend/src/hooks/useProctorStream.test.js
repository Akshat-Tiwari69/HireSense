import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useProctorStream } from './useProctorStream';

const harness = vi.hoisted(() => ({
  sockets: [],
  peers: [],
  iceAnswer: null,
  route: 'relay',
}));

vi.mock('socket.io-client', () => ({
  io: (url, options) => {
    const handlers = {};
    const socket = {
      options,
      emitted: [],
      connected: true,
      on: (event, handler) => {
        handlers[event] = handler;
        return socket;
      },
      emit: (event, payload) => socket.emitted.push([event, payload]),
      timeout: () => ({
        emit: (event, payload, callback) => {
          socket.emitted.push([event, payload]);
          callback(null, harness.iceAnswer);
        },
      }),
      active: true,
      connect: vi.fn(),
      disconnect: vi.fn(),
      fire: (event, payload) => handlers[event]?.(payload),
      sent: (event) => socket.emitted.filter(([name]) => name === event).map(([, payload]) => payload),
    };
    harness.sockets.push(socket);
    return socket;
  },
}));

vi.mock('../lib/videoConnection', () => ({
  openVideoConnection: (options) => {
    const callbacks = {
      signal: options.onSignal, connect: options.onConnect, stream: options.onStream, lost: options.onLost,
    };
    const peer = {
      options,
      signals: [],
      closed: false,
      signal: (data) => peer.signals.push(data),
      close: () => { peer.closed = true; },
      route: async () => harness.route,
      fire: (event, ...args) => callbacks[event]?.(...args),
    };
    harness.peers.push(peer);
    return peer;
  },
}));

const ICE_ANSWER = {
  iceServers: [
    { urls: ['stun:stun.example.com:3478'] },
    { urls: ['turns:turn.example.com:443?transport=tcp'], username: '9999999999:hiresense-candidate-21', credential: 'c' },
  ],
  iceTransportPolicy: 'all',
  expiresAt: 9_999_999_999,
  relay: true,
};

let track;

const flush = () => act(async () => {
  await Promise.resolve();
  await Promise.resolve();
});

const start = async () => {
  const hook = renderHook(() => useProctorStream(21, 'candidate-token', true));
  const socket = harness.sockets.at(-1);
  await act(async () => {
    await socket.fire('connect');
  });
  await act(async () => socket.fire('joined', { assessment_id: 21 }));
  return { hook, socket };
};

const announce = async (socket, payload) => {
  await act(async () => socket.fire('interviewer_joined', payload));
  await flush();
  return harness.peers.at(-1);
};

beforeEach(() => {
  harness.sockets.length = 0;
  harness.peers.length = 0;
  harness.iceAnswer = ICE_ANSWER;
  track = { listeners: {}, stop: vi.fn(), addEventListener(event, listener) { this.listeners[event] = listener; } };
  const stream = { getTracks: () => [track], getVideoTracks: () => [track] };
  Object.defineProperty(navigator, 'mediaDevices', {
    configurable: true,
    value: { getUserMedia: vi.fn().mockResolvedValue(stream) },
  });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('useProctorStream', () => {
  it('makes one connection per viewer with the ICE servers from the server', async () => {
    const { socket } = await start();

    const first = await announce(socket, { viewer: 'viewer-1' });
    const second = await announce(socket, { viewer: 'viewer-2' });

    expect(socket.sent('join_as_candidate')).toEqual([{ assessment_id: 21, access_token: 'candidate-token' }]);
    expect(socket.sent('get_ice_servers')).toEqual([{ assessment_id: 21 }]);
    expect(harness.peers).toHaveLength(2);
    expect(first.options).toMatchObject({
      config: { iceServers: ICE_ANSWER.iceServers, iceTransportPolicy: 'all' },
    });

    first.fire('signal', { type: 'offer', sdp: 'one' });
    second.fire('signal', { candidate: 'c2' });
    expect(socket.sent('webrtc_offer')).toEqual([
      { assessment_id: 21, viewer: 'viewer-1', offer: { type: 'offer', sdp: 'one' } },
    ]);
    expect(socket.sent('ice_candidate')).toEqual([
      { assessment_id: 21, viewer: 'viewer-2', candidate: { candidate: 'c2' }, target: 'interviewer' },
    ]);

    socket.fire('webrtc_answer', { viewer: 'viewer-2', answer: { type: 'answer' } });
    socket.fire('ice_candidate', { viewer: 'viewer-1', candidate: { candidate: 'c1' } });
    expect(first.signals).toEqual([{ candidate: 'c1' }]);
    expect(second.signals).toEqual([{ type: 'answer' }]);
  });

  it('reports a relayed connection to the page and the server', async () => {
    const { hook, socket } = await start();
    const peer = await announce(socket, { viewer: 'viewer-1' });

    expect(hook.result.current.liveVideo).toEqual({ state: 'connecting', route: null, viewers: 1 });
    await act(async () => peer.fire('connect'));
    await flush();

    expect(hook.result.current.liveVideo).toEqual({ state: 'connected', route: 'relay', viewers: 1 });
    expect(socket.sent('video_state')).toEqual([
      { assessment_id: 21, viewer: 'viewer-1', state: 'connecting', route: null },
      { assessment_id: 21, viewer: 'viewer-1', state: 'connected', route: 'relay' },
    ]);
  });

  it('retries a failed connection a few times without calling it a camera problem', async () => {
    const { hook, socket } = await start();
    vi.useFakeTimers();
    let peer = await announce(socket, { viewer: 'viewer-1' });

    for (const delay of [2000, 8000, 30000]) {
      await act(async () => {
        peer.fire('lost');
      });
      expect(hook.result.current.liveVideo.state).toBe('failed');
      await act(async () => {
        vi.advanceTimersByTime(delay);
      });
      await flush();
      expect(harness.peers.at(-1)).not.toBe(peer);
      peer = harness.peers.at(-1);
    }
    await act(async () => peer.fire('lost'));
    await act(async () => {
      vi.advanceTimersByTime(60_000);
    });

    expect(harness.peers).toHaveLength(4);
    expect(hook.result.current.liveVideo.state).toBe('failed');
    expect(hook.result.current.cameraError).toBeNull();
    expect(socket.sent('video_state').filter(({ state }) => state === 'failed')).toHaveLength(4);
  });

  it('gives up on a connection that never comes up, then retries it', async () => {
    const { hook, socket } = await start();
    vi.useFakeTimers();
    const stuck = await announce(socket, { viewer: 'viewer-1' });

    await act(async () => {
      vi.advanceTimersByTime(29_999);
    });
    expect(hook.result.current.liveVideo.state).toBe('connecting');
    await act(async () => {
      vi.advanceTimersByTime(1);
    });

    expect(stuck.closed).toBe(true);
    expect(hook.result.current.liveVideo.state).toBe('failed');
    expect(socket.sent('video_state').at(-1)).toEqual({ assessment_id: 21, viewer: 'viewer-1', state: 'failed', route: null });
    await act(async () => {
      vi.advanceTimersByTime(2000);
    });
    await flush();
    expect(harness.peers).toHaveLength(2);
  });

  it('closes only the connection of a viewer who left', async () => {
    const { hook, socket } = await start();
    const first = await announce(socket, { viewer: 'viewer-1' });
    const second = await announce(socket, { viewer: 'viewer-2' });

    await act(async () => socket.fire('interviewer_disconnected', { viewer: 'viewer-1' }));

    expect(first.closed).toBe(true);
    expect(second.closed).toBe(false);
    expect(hook.result.current.liveVideo.viewers).toBe(1);
    expect(socket.sent('video_state').some(({ state }) => state === 'closed')).toBe(false);
  });

  it('starts over after the socket reconnects', async () => {
    const { hook, socket } = await start();
    const peer = await announce(socket, { viewer: 'viewer-1' });

    await act(async () => socket.fire('disconnect'));
    expect(peer.closed).toBe(true);
    expect(hook.result.current.liveVideo).toEqual({ state: 'idle', route: null, viewers: 0 });
    expect(hook.result.current.isStreaming).toBe(false);

    await act(async () => socket.fire('connect'));
    expect(socket.sent('join_as_candidate')).toHaveLength(2);
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1);
  });

  it('keeps camera problems apart from connection problems', async () => {
    const { hook, socket } = await start();

    await act(async () => socket.fire('error', { message: 'Candidate is already connected to this assessment' }));
    expect(hook.result.current.connectionError).toBe('Candidate is already connected to this assessment');
    expect(hook.result.current.cameraError).toBeNull();

    await act(async () => track.listeners.ended());
    expect(hook.result.current.cameraError).toBe('Camera access ended during the assessment.');
  });

  it('still talks to an older server that names no viewer', async () => {
    const { socket } = await start();
    const peer = await announce(socket, {});

    peer.fire('signal', { type: 'offer', sdp: 'one' });
    socket.fire('webrtc_answer', { answer: { type: 'answer' } });

    expect(socket.sent('webrtc_offer')).toEqual([{ assessment_id: 21, offer: { type: 'offer', sdp: 'one' } }]);
    expect(peer.signals).toEqual([{ type: 'answer' }]);
  });

  it('connects without servers when the server cannot give any', async () => {
    harness.iceAnswer = { error: 'Too many requests' };
    const { socket } = await start();

    const peer = await announce(socket, { viewer: 'viewer-1' });

    expect(peer.options.config).toEqual({ iceServers: [], iceTransportPolicy: 'all' });
    await announce(socket, { viewer: 'viewer-2' });
    expect(socket.sent('get_ice_servers')).toHaveLength(2);
  });

  it('asks again when the server refused the socket, and stops when the page closes', async () => {
    const { hook, socket } = await start();
    vi.useFakeTimers();
    // A lost network: the browser retries on its own.
    act(() => socket.fire('disconnect', 'transport close'));
    expect(hook.result.current.connectionError).toMatch(/Reconnecting automatically/);
    act(() => socket.fire('connect_error', new Error('websocket error')));
    vi.advanceTimersByTime(60_000);
    expect(socket.connect).not.toHaveBeenCalled();

    // A refusal: only the page can try again.
    socket.active = false;
    for (const [delay, calls] of [[2000, 1], [5000, 2], [10_000, 3], [20_000, 4], [30_000, 5], [30_000, 6]]) {
      act(() => socket.fire('connect_error', new Error('refused')));
      vi.advanceTimersByTime(delay - 1);
      expect(socket.connect).toHaveBeenCalledTimes(calls - 1);
      vi.advanceTimersByTime(1);
      expect(socket.connect).toHaveBeenCalledTimes(calls);
    }

    act(() => socket.fire('connect_error', new Error('refused')));
    hook.unmount();
    vi.advanceTimersByTime(60_000);
    expect(socket.connect).toHaveBeenCalledTimes(6);
  });

  it('joins again with the same camera after the connection returns', async () => {
    const { hook, socket } = await start();
    act(() => socket.fire('disconnect', 'ping timeout'));
    expect(hook.result.current.isStreaming).toBe(false);

    await act(async () => socket.fire('connect'));
    await act(async () => socket.fire('joined', { assessment_id: 21 }));

    expect(socket.sent('join_as_candidate')).toHaveLength(2);
    expect(navigator.mediaDevices.getUserMedia).toHaveBeenCalledTimes(1);
    expect(hook.result.current.connectionError).toBeNull();
    expect(hook.result.current.isStreaming).toBe(true);
  });

  it('says so when a newer window took over', async () => {
    const { hook, socket } = await start();
    act(() => socket.fire('disconnect', 'io server disconnect'));
    expect(hook.result.current.connectionError).toMatch(/window where you last opened/);
    expect(socket.connect).not.toHaveBeenCalled();
  });
});
