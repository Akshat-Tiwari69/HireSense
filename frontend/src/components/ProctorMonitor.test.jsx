import { act, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import ProctorMonitor from './ProctorMonitor';

const harness = vi.hoisted(() => ({ token: 'staff-jwt', sockets: [], peers: [], route: 'relay' }));

vi.mock('../contexts/AuthContext', () => ({
  useAuth: () => ({ token: harness.token, user: { id: 7 } }),
}));

vi.mock('socket.io-client', () => ({
  io: (url, options) => {
    const handlers = {};
    const socket = {
      options,
      emitted: [],
      pendingAcks: [],
      connected: true,
      on: (event, handler) => {
        handlers[event] = handler;
        return socket;
      },
      emit: (event, payload) => socket.emitted.push([event, payload]),
      timeout: () => ({
        emit: (event, payload, callback) => {
          socket.emitted.push([event, payload]);
          socket.pendingAcks.push(callback);
        },
      }),
      active: true,
      connect: vi.fn(),
      disconnect: vi.fn(),
      fire: (event, payload) => handlers[event]?.(payload),
      sent: (event) => socket.emitted.filter(([name]) => name === event).map(([, payload]) => payload),
      answerIce: async (reply) => {
        const callback = socket.pendingAcks.shift();
        await act(async () => callback(null, reply));
      },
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

const settings = (expiresAt) => ({
  iceServers: [{ urls: ['turns:turn.example.com:443?transport=tcp'], username: 'u', credential: 'c' }],
  iceTransportPolicy: 'relay',
  expiresAt,
  relay: true,
});
const LATER = Math.floor(Date.now() / 1000) + 2 * 60 * 60;

const open = async () => {
  render(<ProctorMonitor assessmentId={21} onClose={() => {}} />);
  const socket = harness.sockets.at(-1);
  // The connect handler waits for the ICE answer, so it is not awaited here.
  await act(async () => {
    socket.fire('connect');
  });
  return socket;
};

beforeEach(() => {
  harness.sockets.length = 0;
  harness.peers.length = 0;
});

afterEach(() => {
  vi.useRealTimers();
});

describe('ProctorMonitor', () => {
  it('keeps the video when the session is renewed, and reconnects with the new token', async () => {
    const { rerender } = render(<ProctorMonitor assessmentId={21} onClose={() => {}} />);
    harness.token = 'renewed-jwt';
    rerender(<ProctorMonitor assessmentId={21} onClose={() => {}} />);
    harness.token = 'staff-jwt';

    expect(harness.sockets).toHaveLength(1);
    const send = vi.fn();
    harness.sockets[0].options.auth(send);
    expect(send).toHaveBeenCalledWith({ role: 'staff', assessment_id: 21, token: 'renewed-jwt' });
  });

  it('joins only once it has the ICE servers, and connects through them', async () => {
    const socket = await open();

    expect(socket.sent('get_ice_servers')).toEqual([{ assessment_id: 21 }]);
    expect(socket.sent('join_as_interviewer')).toEqual([]);
    await socket.answerIce(settings(LATER));
    expect(socket.sent('join_as_interviewer')).toEqual([{ assessment_id: 21, user_id: 7, token: 'staff-jwt' }]);

    await act(async () => socket.fire('joined', { candidate_present: true }));
    await act(async () => socket.fire('webrtc_offer', { offer: { type: 'offer', sdp: 'x' } }));
    const [peer] = harness.peers;
    expect(peer.options).toMatchObject({
      config: { iceServers: settings(LATER).iceServers, iceTransportPolicy: 'relay' },
    });
    expect(screen.getByText('Connecting video')).toBeInTheDocument();

    socket.fire('ice_candidate', { candidate: { candidate: 'c1' } });
    await act(async () => peer.fire('connect'));

    expect(peer.signals).toEqual([{ type: 'offer', sdp: 'x' }, { candidate: 'c1' }]);
    expect(await screen.findByText('Video connected through relay')).toBeInTheDocument();
    expect(socket.sent('video_state')).toEqual([
      { assessment_id: 21, state: 'connecting', route: null },
      { assessment_id: 21, state: 'connected', route: 'relay' },
    ]);
    expect(socket.sent('get_ice_servers')).toHaveLength(1);
  });

  it('keeps ICE candidates that arrive while expiring credentials are renewed', async () => {
    const socket = await open();
    await socket.answerIce(settings(Math.floor(Date.now() / 1000) + 60));

    await act(async () => socket.fire('webrtc_offer', { offer: { type: 'offer', sdp: 'x' } }));
    socket.fire('ice_candidate', { candidate: { candidate: 'early' } });
    expect(harness.peers).toHaveLength(0);
    expect(socket.sent('get_ice_servers')).toHaveLength(2);

    await socket.answerIce(settings(LATER));

    expect(harness.peers).toHaveLength(1);
    expect(harness.peers[0].signals).toEqual([{ type: 'offer', sdp: 'x' }, { candidate: 'early' }]);
  });

  it('explains a failed connection and recovers when the candidate retries', async () => {
    const socket = await open();
    await socket.answerIce(settings(LATER));
    await act(async () => socket.fire('webrtc_offer', { offer: { type: 'offer', sdp: 'x' } }));
    const [first] = harness.peers;

    await act(async () => {
      first.fire('lost');
    });

    expect(screen.getByText('Video connection failed')).toBeInTheDocument();
    expect(screen.getByRole('alert')).toHaveTextContent('retries on its own');
    expect(socket.sent('video_state').at(-1)).toEqual({ assessment_id: 21, state: 'failed', route: null });

    await act(async () => socket.fire('webrtc_offer', { offer: { type: 'offer', sdp: 'y' } }));

    expect(harness.peers).toHaveLength(2);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(screen.getByText('Connecting video')).toBeInTheDocument();
  });

  it('calls a connection that never comes up a failure', async () => {
    const socket = await open();
    await socket.answerIce(settings(LATER));
    vi.useFakeTimers();
    await act(async () => socket.fire('webrtc_offer', { offer: { type: 'offer', sdp: 'x' } }));

    await act(async () => {
      vi.advanceTimersByTime(30_000);
    });

    expect(harness.peers[0].closed).toBe(true);
    expect(screen.getByText('Video connection failed')).toBeInTheDocument();
    expect(socket.sent('video_state').at(-1)).toEqual({ assessment_id: 21, state: 'failed', route: null });
  });

  it('drops the video when the candidate leaves', async () => {
    const socket = await open();
    await socket.answerIce(settings(LATER));
    await act(async () => socket.fire('webrtc_offer', { offer: { type: 'offer', sdp: 'x' } }));

    await act(async () => socket.fire('candidate_disconnected'));

    expect(harness.peers[0].closed).toBe(true);
    expect(screen.getByText('Waiting for candidate')).toBeInTheDocument();
    expect(socket.sent('video_state').map(({ state }) => state)).toEqual(['connecting']);
  });

  it('names the candidate and says when they have submitted', async () => {
    render(<ProctorMonitor assessmentId={21} candidateName="Nisha Kapoor" onClose={() => {}} />);
    const socket = harness.sockets.at(-1);
    expect(screen.getByText(/Nisha Kapoor · Assessment #21/)).toBeInTheDocument();
    await act(async () => { socket.fire('connect'); });

    act(() => socket.fire('assessment_ended', { assessment_id: 21 }));
    act(() => socket.fire('disconnect', 'io client disconnect'));

    expect(screen.getByText('The candidate has submitted the assessment')).toBeInTheDocument();
    expect(screen.queryByText('Waiting for the candidate')).not.toBeInTheDocument();
    expect(socket.disconnect).toHaveBeenCalled();
  });

  it('tries again after refusals, then says the session has ended', async () => {
    const socket = await open();
    vi.useFakeTimers();
    socket.active = false;
    for (let refusal = 1; refusal < 5; refusal += 1) {
      act(() => socket.fire('connect_error', new Error('refused')));
      expect(screen.getByText(/Retrying automatically/)).toBeInTheDocument();
      vi.advanceTimersByTime(30_000);
      expect(socket.connect).toHaveBeenCalledTimes(refusal);
    }
    act(() => socket.fire('connect_error', new Error('refused')));
    vi.advanceTimersByTime(60_000);

    expect(screen.getByText(/This session has ended/)).toBeInTheDocument();
    expect(socket.connect).toHaveBeenCalledTimes(4);
  });
});
