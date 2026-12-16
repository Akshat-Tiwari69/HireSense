import { useEffect, useState } from 'react';
import { io } from 'socket.io-client';
import '../lib/nodeProcessShim';
import SimplePeer from 'simple-peer';

import { API_BASE_URL } from '../services/api';
import {
  CONNECT_TIMEOUT_MS,
  RETRY_DELAYS_MS,
  iceSettingsAreFresh,
  peerRoute,
  requestIceSettings,
  rtcConfiguration,
  summarizeConnections,
} from '../lib/proctoringVideo';

const CAMERA_CONSTRAINTS = {
  video: {
    facingMode: 'user',
    width: { ideal: 640 },
    height: { ideal: 480 },
  },
  audio: false,
};

// An older server announces viewers without an id; its messages then go to all.
const ANY_VIEWER = '';
const IDLE_VIDEO = { state: 'idle', route: null, viewers: 0 };

/**
 * Owns the candidate camera and one WebRTC connection per staff viewer.
 * Keeping camera acquisition here prevents duplicate browser media streams.
 *
 * cameraError is about the camera itself, which the page records as a
 * proctoring event. connectionError and liveVideo are about the network,
 * which is not the candidate's doing, so the page only shows them.
 */
export const useProctorStream = (assessmentId, accessToken, enabled) => {
  const [mediaStream, setMediaStream] = useState(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [cameraError, setCameraError] = useState(null);
  const [connectionError, setConnectionError] = useState(null);
  const [liveVideo, setLiveVideo] = useState(IDLE_VIDEO);

  useEffect(() => {
    if (!enabled || !assessmentId || !accessToken) return undefined;

    let cancelled = false;
    let localStream = null;
    let iceSettings = null;
    let icePromise = null;
    // viewer id -> { peer, state, route, attempt, retryTimer, connectTimer }
    const connections = new Map();
    const socket = io(API_BASE_URL || window.location.origin, {
      transports: ['websocket', 'polling'],
      auth: {
        role: 'candidate',
        assessment_id: assessmentId,
        access_token: accessToken,
      },
    });

    const viewerFields = (viewer) => (viewer === ANY_VIEWER ? {} : { viewer });
    const publish = () => {
      if (!cancelled) setLiveVideo(summarizeConnections([...connections.values()]));
    };
    const report = (viewer, state, route = null) => {
      socket.emit('video_state', {
        assessment_id: assessmentId,
        ...viewerFields(viewer),
        state,
        route,
      });
    };

    const getIceSettings = () => {
      if (iceSettingsAreFresh(iceSettings)) return Promise.resolve(iceSettings);
      if (!icePromise) {
        icePromise = requestIceSettings(socket, assessmentId).then((settings) => {
          iceSettings = settings;
          icePromise = null;
          return settings;
        });
      }
      return icePromise;
    };

    // Forget the connection first: simple-peer reports 'close' a moment after
    // destroy(), and a connection that is no longer in the map is ignored.
    const dropConnection = (viewer) => {
      const entry = connections.get(viewer);
      if (!entry) return;
      connections.delete(viewer);
      clearTimeout(entry.retryTimer);
      clearTimeout(entry.connectTimer);
      entry.peer?.destroy();
    };

    const closeAll = () => {
      [...connections.keys()].forEach(dropConnection);
      publish();
    };

    const startConnection = async (viewer, attempt = 0) => {
      if (!localStream || cancelled) return;
      dropConnection(viewer);
      const entry = {
        peer: null, state: 'connecting', route: null, attempt, retryTimer: null, connectTimer: null,
      };
      connections.set(viewer, entry);
      publish();
      report(viewer, 'connecting');

      const settings = await getIceSettings();
      if (cancelled || connections.get(viewer) !== entry) return;

      const peer = new SimplePeer({
        initiator: true,
        trickle: true,
        stream: localStream,
        config: rtcConfiguration(settings),
      });
      entry.peer = peer;

      peer.on('signal', (signal) => {
        if (signal.type === 'offer') {
          socket.emit('webrtc_offer', {
            assessment_id: assessmentId,
            ...viewerFields(viewer),
            offer: signal,
          });
        } else {
          socket.emit('ice_candidate', {
            assessment_id: assessmentId,
            ...viewerFields(viewer),
            candidate: signal,
            target: 'interviewer',
          });
        }
      });
      peer.on('connect', async () => {
        clearTimeout(entry.connectTimer);
        const route = await peerRoute(peer);
        if (connections.get(viewer) !== entry) return;
        entry.state = 'connected';
        entry.route = route;
        entry.attempt = 0;
        publish();
        report(viewer, 'connected', route);
      });

      // An error comes before 'close', so the first of the two decides. A
      // clean close usually means the viewer left, and the server's notice
      // then cancels the retry.
      const lose = (state) => {
        if (connections.get(viewer) !== entry || entry.state === 'failed' || entry.state === 'closed') return;
        clearTimeout(entry.connectTimer);
        entry.state = state;
        entry.route = null;
        publish();
        report(viewer, state);
        const delay = RETRY_DELAYS_MS[entry.attempt];
        if (delay !== undefined) {
          entry.retryTimer = setTimeout(() => {
            if (connections.get(viewer) === entry) startConnection(viewer, entry.attempt + 1);
          }, delay);
        }
      };
      peer.on('error', () => lose('failed'));
      peer.on('close', () => lose('closed'));
      entry.connectTimer = setTimeout(() => {
        if (connections.get(viewer) !== entry || entry.state !== 'connecting') return;
        lose('failed');
        peer.destroy();
      }, CONNECT_TIMEOUT_MS);
    };

    socket.on('connect', async () => {
      setConnectionError(null);
      if (localStream) {
        socket.emit('join_as_candidate', {
          assessment_id: assessmentId,
          access_token: accessToken,
        });
        return;
      }
      try {
        localStream = await navigator.mediaDevices.getUserMedia(CAMERA_CONSTRAINTS);
        if (cancelled) {
          localStream.getTracks().forEach((track) => track.stop());
          return;
        }

        for (const track of localStream.getVideoTracks()) {
          track.addEventListener('ended', () => {
            setIsStreaming(false);
            setCameraError('Camera access ended during the assessment.');
          });
        }

        setMediaStream(localStream);
        setCameraError(null);
        socket.emit('join_as_candidate', {
          assessment_id: assessmentId,
          access_token: accessToken,
        });
      } catch {
        setCameraError('Camera access is required for this proctored assessment.');
      }
    });

    socket.on('joined', () => setIsStreaming(true));
    socket.on('interviewer_joined', ({ viewer } = {}) => {
      startConnection(typeof viewer === 'string' ? viewer : ANY_VIEWER);
    });
    socket.on('interviewer_disconnected', ({ viewer } = {}) => {
      if (typeof viewer === 'string') dropConnection(viewer);
      else [...connections.keys()].forEach(dropConnection);
      publish();
    });
    socket.on('webrtc_answer', ({ viewer, answer } = {}) => {
      const peer = connections.get(typeof viewer === 'string' ? viewer : ANY_VIEWER)?.peer;
      if (answer && peer) peer.signal(answer);
    });
    socket.on('ice_candidate', ({ viewer, candidate } = {}) => {
      const peer = connections.get(typeof viewer === 'string' ? viewer : ANY_VIEWER)?.peer;
      if (candidate && peer) peer.signal(candidate);
    });
    socket.on('connect_error', () => {
      setConnectionError('Unable to connect to live proctoring. Retrying automatically.');
    });
    socket.on('error', ({ message } = {}) => {
      setConnectionError(message || 'Live proctoring encountered an error.');
    });
    socket.on('disconnect', () => {
      setIsStreaming(false);
      // The server forgets viewers when the socket drops; fresh connections
      // start when the viewers are announced again after reconnecting.
      closeAll();
    });

    return () => {
      cancelled = true;
      [...connections.keys()].forEach(dropConnection);
      localStream?.getTracks().forEach((track) => track.stop());
      socket.disconnect();
      setMediaStream(null);
      setIsStreaming(false);
      setLiveVideo(IDLE_VIDEO);
    };
  }, [assessmentId, accessToken, enabled]);

  return { mediaStream, isStreaming, cameraError, connectionError, liveVideo };
};
