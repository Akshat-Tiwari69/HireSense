import { useEffect, useState } from 'react';
import { io } from 'socket.io-client';

import { API_BASE_URL } from '../services/api';
import {
  CONNECT_TIMEOUT_MS,
  RETRY_DELAYS_MS,
  createSocketRetry,
  iceSettingsAreFresh,
  requestIceSettings,
  rtcConfiguration,
  summarizeConnections,
} from '../lib/proctoringVideo';
import { openVideoConnection } from '../lib/videoConnection';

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
      transports: ['websocket'],
      auth: {
        role: 'candidate',
        assessment_id: assessmentId,
        access_token: accessToken,
      },
    });

    const retry = createSocketRetry(socket);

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

    const dropConnection = (viewer) => {
      const entry = connections.get(viewer);
      if (!entry) return;
      connections.delete(viewer);
      clearTimeout(entry.retryTimer);
      clearTimeout(entry.connectTimer);
      entry.peer?.close();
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

      const lose = () => {
        if (connections.get(viewer) !== entry || entry.state === 'failed') return;
        clearTimeout(entry.connectTimer);
        entry.state = 'failed';
        entry.route = null;
        publish();
        report(viewer, 'failed');
        const delay = RETRY_DELAYS_MS[entry.attempt];
        if (delay !== undefined) {
          entry.retryTimer = setTimeout(() => {
            if (connections.get(viewer) === entry) startConnection(viewer, entry.attempt + 1);
          }, delay);
        }
      };
      const peer = openVideoConnection({
        stream: localStream,
        config: rtcConfiguration(settings),
        onSignal: (signal) => {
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
        },
        onConnect: async () => {
          clearTimeout(entry.connectTimer);
          const route = await peer.route();
          // It can fail, or the viewer leave, in the meantime.
          if (connections.get(viewer) !== entry || entry.state === 'failed') return;
          entry.state = 'connected';
          entry.route = route;
          entry.attempt = 0;
          publish();
          report(viewer, 'connected', route);
        },
        onLost: lose,
      });
      entry.peer = peer;
      entry.connectTimer = setTimeout(() => {
        if (connections.get(viewer) !== entry || entry.state !== 'connecting') return;
        lose();
        peer.close();
      }, CONNECT_TIMEOUT_MS);
    };

    socket.on('connect', async () => {
      retry.connected();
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
      retry.refused();
      setConnectionError('Unable to connect to live proctoring. Retrying automatically.');
    });
    socket.on('error', ({ message } = {}) => {
      setConnectionError(message || 'Live proctoring encountered an error.');
    });
    socket.on('disconnect', (reason) => {
      setIsStreaming(false);
      // The server closes a socket only when the same candidate opened a newer one.
      setConnectionError(reason === 'io server disconnect'
        ? 'Live video continues in the window where you last opened this assessment. Reload this page to use it here.'
        : 'The connection to live proctoring was lost. Reconnecting automatically; you can keep working.');
      // The server forgets viewers when the socket drops; fresh connections
      // start when the viewers are announced again after reconnecting.
      closeAll();
    });

    return () => {
      cancelled = true;
      retry.stop();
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
