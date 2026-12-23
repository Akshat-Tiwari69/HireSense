import { useEffect, useRef, useState } from 'react';
import { io } from 'socket.io-client';
import { AlertCircle, CheckCircle2, Loader2, Video, Wifi, WifiOff } from 'lucide-react';
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from './ui/dialog';
import { API_BASE_URL } from '../services/api';
import { useAuth } from '../contexts/AuthContext';
import {
  CONNECT_TIMEOUT_MS,
  createSocketRetry,
  iceSettingsAreFresh,
  requestIceSettings,
  rtcConfiguration,
} from '../lib/proctoringVideo';
import { openVideoConnection } from '../lib/videoConnection';

// ICE candidates that arrive while the connection is still being made.
const MAX_PENDING_SIGNALS = 64;

// Refusals in a row after which the session has most likely ended.
const MAX_REFUSALS = 5;

const ProctorMonitor = ({ assessmentId, candidateName = null, onClose }) => {
  const { token, user } = useAuth();
  const [connected, setConnected] = useState(false);
  const [candidatePresent, setCandidatePresent] = useState(false);
  const [error, setError] = useState(null);
  const [ended, setEnded] = useState(false);
  const [hasActiveStream, setHasActiveStream] = useState(false);
  // idle, connecting, connected or failed; route is direct or relay once connected.
  const [video, setVideo] = useState({ state: 'idle', route: null });

  const videoRef = useRef(null);
  // Renewing the session must not restart the video; a reconnect takes the newest token.
  const tokenRef = useRef(token);
  useEffect(() => { tokenRef.current = token; }, [token]);

  useEffect(() => {
    let cancelled = false;
    let over = false;
    let iceSettings = null;
    let peer = null;
    let pendingSignals = [];
    let offerSerial = 0;
    let connectTimer = null;

    const socket = io(API_BASE_URL, {
      transports: ['websocket'],
      auth: (send) => send({
        role: 'staff',
        assessment_id: assessmentId,
        token: tokenRef.current,
      }),
    });

    const retry = createSocketRetry(socket);

    const report = (state, route = null) => {
      socket.emit('video_state', { assessment_id: assessmentId, state, route });
    };

    const destroyPeer = () => {
      const old = peer;
      peer = null;
      pendingSignals = [];
      clearTimeout(connectTimer);
      old?.close();
      if (videoRef.current) videoRef.current.srcObject = null;
      setHasActiveStream(false);
    };

    const handleOffer = async (offer) => {
      const serial = ++offerSerial;
      destroyPeer();
      setError(null);
      setVideo({ state: 'connecting', route: null });
      report('connecting');
      if (!iceSettingsAreFresh(iceSettings)) {
        iceSettings = await requestIceSettings(socket, assessmentId);
      }
      if (cancelled || serial !== offerSerial) return;

      const lose = () => {
        if (peer !== current) return;
        peer = null;
        clearTimeout(connectTimer);
        setHasActiveStream(false);
        setVideo({ state: 'failed', route: null });
        report('failed');
        setError('The video connection failed. The candidate\'s browser retries on its own; integrity events are still recorded.');
      };
      const current = openVideoConnection({
        config: rtcConfiguration(iceSettings),
        onSignal: (signal) => {
          if (signal.type === 'answer') {
            socket.emit('webrtc_answer', { assessment_id: assessmentId, answer: signal });
            return;
          }
          socket.emit('ice_candidate', {
            assessment_id: assessmentId,
            candidate: signal,
            target: 'candidate',
          });
        },
        onStream: (stream) => {
          if (peer !== current || !videoRef.current) return;
          videoRef.current.srcObject = stream;
          setHasActiveStream(true);
          setError(null);
        },
        onConnect: async () => {
          if (peer !== current) return;
          clearTimeout(connectTimer);
          const route = await current.route();
          if (peer !== current) return;
          setVideo({ state: 'connected', route });
          report('connected', route);
        },
        onLost: lose,
      });
      peer = current;
      connectTimer = setTimeout(() => {
        if (peer !== current) return;
        lose();
        current.close();
      }, CONNECT_TIMEOUT_MS);

      current.signal(offer);
      pendingSignals.forEach((signal) => current.signal(signal));
      pendingSignals = [];
    };

    socket.on('connect', async () => {
      retry.connected();
      setConnected(true);
      setError(null);
      // Settings come first, so the candidate's offer never waits for them.
      iceSettings = await requestIceSettings(socket, assessmentId);
      if (cancelled || !socket.connected) return;
      socket.emit('join_as_interviewer', {
        assessment_id: assessmentId,
        user_id: user?.id,
        token: tokenRef.current,
      });
    });

    socket.on('joined', (data) => {
      setCandidatePresent(Boolean(data?.candidate_present));
    });

    socket.on('candidate_joined', () => {
      setCandidatePresent(true);
      setError(null);
    });

    socket.on('webrtc_offer', (data) => {
      if (data?.offer) handleOffer(data.offer);
    });

    socket.on('ice_candidate', (data) => {
      if (!data?.candidate) return;
      if (peer) peer.signal(data.candidate);
      else if (pendingSignals.length < MAX_PENDING_SIGNALS) pendingSignals.push(data.candidate);
    });

    socket.on('candidate_disconnected', () => {
      offerSerial += 1;
      setCandidatePresent(false);
      destroyPeer();
      setVideo({ state: 'idle', route: null });
    });

    socket.on('assessment_ended', () => {
      over = true;
      offerSerial += 1;
      destroyPeer();
      setCandidatePresent(false);
      setVideo({ state: 'idle', route: null });
      setError(null);
      setEnded(true);
      socket.disconnect();
    });

    socket.on('error', (data) => {
      setError(data?.message || 'The monitoring service reported a connection error.');
    });

    socket.on('connect_error', () => {
      setConnected(false);
      if (retry.refused() >= MAX_REFUSALS) {
        retry.stop();
        setError('This session has ended, or you no longer have access to it. Close this window and check the list.');
        return;
      }
      setError('Unable to reach the live monitoring service. Retrying automatically.');
    });

    socket.on('disconnect', (reason) => {
      offerSerial += 1;
      setConnected(false);
      destroyPeer();
      setVideo({ state: 'idle', route: null });
      // The server closes a socket only when the same person opened a newer monitor.
      if (reason === 'io server disconnect' && !over) {
        setError('You opened this monitor in another window, so the video moved there.');
      }
    });

    return () => {
      cancelled = true;
      retry.stop();
      destroyPeer();
      socket.disconnect();
    };
  }, [assessmentId, user?.id]);

  let streamLabel = candidatePresent ? 'Candidate connected; waiting for video' : 'Waiting for candidate';
  if (ended) streamLabel = 'Assessment submitted';
  if (video.state === 'connecting') streamLabel = 'Connecting video';
  if (video.state === 'failed') streamLabel = 'Video connection failed';
  if (video.state === 'connected') {
    streamLabel = {
      direct: 'Video connected directly',
      relay: 'Video connected through relay',
    }[video.route] || 'Video connected';
  }
  const waitingForVideo = video.state === 'connecting' || (candidatePresent && video.state === 'idle');
  const chipStyle = {
    connected: 'border-blue-800 bg-blue-950/60 text-blue-300',
    failed: 'border-red-800 bg-red-950/60 text-red-300',
  }[video.state] || 'border-slate-700 bg-slate-900 text-slate-300';

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose(); }}>
      <DialogContent className="flex max-h-[calc(100vh-1.5rem)] max-w-6xl flex-col gap-0 overflow-hidden border-slate-700 bg-slate-950 p-0 text-slate-200 shadow-xl sm:max-h-[calc(100vh-3rem)] sm:p-0 [&>button]:right-5 [&>button]:top-5 [&>button]:text-slate-300 [&>button]:opacity-100 [&>button]:focus:ring-blue-400 [&>button]:focus:ring-offset-slate-900 [&>button]:hover:bg-slate-800">
        <DialogHeader className="border-b border-slate-800 bg-slate-900 px-4 py-4 pr-14 text-left sm:px-6 sm:pr-16">
          <div className="min-w-0">
            <p className="text-xs font-semibold uppercase tracking-[0.16em] text-blue-300">Authorized live view</p>
            <DialogTitle className="mt-1 text-lg text-white sm:text-xl">Candidate monitor</DialogTitle>
            <DialogDescription className="mt-1 text-slate-400">
              {candidateName ? `${candidateName} · ` : ''}Assessment #{assessmentId} · Use integrity events as review signals, not automatic conclusions.
            </DialogDescription>
          </div>
        </DialogHeader>

        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto p-4 sm:p-6">
          <div className="mb-4 flex flex-wrap gap-2" aria-live="polite">
            <div className={`inline-flex items-center gap-2 rounded-md border px-2.5 py-1 text-xs font-medium ${
              connected || ended
                ? 'border-emerald-800 bg-emerald-950/60 text-emerald-300'
                : 'border-red-800 bg-red-950/60 text-red-300'
            }`}>
              {connected || ended ? <Wifi className="h-3.5 w-3.5" aria-hidden="true" /> : <WifiOff className="h-3.5 w-3.5" aria-hidden="true" />}
              {ended ? 'Session ended' : connected ? 'Service connected' : 'Service reconnecting'}
            </div>
            <div className={`inline-flex items-center gap-2 rounded-md border px-2.5 py-1 text-xs font-medium ${chipStyle}`}>
              {waitingForVideo
                ? <Loader2 className="h-3.5 w-3.5 animate-spin motion-reduce:animate-none" aria-hidden="true" />
                : <Video className="h-3.5 w-3.5" aria-hidden="true" />}
              {streamLabel}
            </div>
          </div>

          <div className="relative flex min-h-[18rem] flex-1 items-center justify-center overflow-hidden rounded-lg border border-slate-800 bg-black sm:min-h-[30rem]">
            {error && !hasActiveStream ? (
              <div className="mx-6 max-w-lg rounded-lg border border-red-900 bg-red-950/70 p-5 text-center" role="alert">
                <AlertCircle className="mx-auto h-6 w-6 text-red-300" aria-hidden="true" />
                <p className="mt-3 text-sm font-medium text-red-100">Video unavailable</p>
                <p className="mt-1 text-sm leading-6 text-red-300">{error}</p>
              </div>
            ) : null}

            {ended ? (
              <div className="px-6 text-center" role="status">
                <CheckCircle2 className="mx-auto h-7 w-7 text-emerald-300" aria-hidden="true" />
                <p className="mt-4 text-sm font-medium text-slate-200">The candidate has submitted the assessment</p>
                <p className="mt-1 text-sm text-slate-400">Close this window to review the integrity events and record a verdict.</p>
              </div>
            ) : null}

            {!error && !hasActiveStream && !ended ? (
              <div className="px-6 text-center" aria-live="polite">
                <Loader2 className="mx-auto h-7 w-7 animate-spin text-blue-300 motion-reduce:animate-none" aria-hidden="true" />
                <p className="mt-4 text-sm font-medium text-slate-200">
                  {candidatePresent ? "Connecting to the candidate's camera" : 'Waiting for the candidate'}
                </p>
                <p className="mt-1 text-sm text-slate-500">
                  {candidatePresent
                    ? 'When a direct connection is blocked, the video goes through a relay server.'
                    : 'The camera feed will appear when the assessment session connects.'}
                </p>
              </div>
            ) : null}

            <video
              ref={videoRef}
              autoPlay
              playsInline
              className={`h-full w-full bg-black object-contain ${hasActiveStream ? 'block' : 'hidden'}`}
              aria-label="Live candidate camera feed"
            />
          </div>

          <div className="mt-4 flex items-start gap-3 rounded-lg border border-slate-800 bg-slate-900/70 px-4 py-3 text-sm text-slate-400">
            <Video className="mt-0.5 h-4 w-4 shrink-0 text-slate-300" aria-hidden="true" />
            <p>Only authorized staff can view this encrypted session feed. Review any detected event in context before recording a decision.</p>
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
};

export default ProctorMonitor;
