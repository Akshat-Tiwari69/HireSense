import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  CalendarClock,
  Check,
  Clock3,
  Code2,
  LoaderCircle,
  MonitorSmartphone,
  ShieldCheck,
  Video,
  VideoOff,
  Wifi,
} from 'lucide-react';

import Logo from '../Logo';
import { Button } from '../ui/button';
import { describeCameraError, formatWaitTime } from '../../lib/assessment';
import { formatLocalDateTime } from '../../lib/datetime';

// The wording on this screen is the assessment rules version that the server
// names in verification.rules_version (ASSESSMENT_RULES_VERSION in
// backend/assessment_db.py). Change that version whenever these rules change.

const LOBBY_CAMERA = {
  video: { facingMode: 'user', width: { ideal: 640 }, height: { ideal: 480 } },
  audio: false,
};

const SECTION_COPY = {
  knowledge: { label: 'Knowledge', icon: BookOpen, one: 'multiple-choice question', many: 'multiple-choice questions' },
  coding: { label: 'Practical exercise', icon: Code2, one: 'coding problem, in Python or JavaScript', many: 'coding problems' },
  workstyle: { label: 'Work style', icon: ShieldCheck, one: 'scenario about how you work', many: 'scenarios about how you work' },
};

const formatClockTime = (timestamp) => new Date(timestamp).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });

const Rule = ({ icon: Icon, title, children }) => (
  <li className="flex gap-3">
    <span className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg bg-slate-100 text-slate-700">
      <Icon className="h-4 w-4" aria-hidden="true" />
    </span>
    <div className="min-w-0">
      <p className="text-sm font-medium text-slate-950">{title}</p>
      <div className="mt-0.5 text-sm leading-6 text-slate-600">{children}</div>
    </div>
  </li>
);

const CheckRow = ({ icon: Icon, label, status, children }) => (
  <div className="flex items-start gap-3">
    <Icon className="mt-0.5 h-4 w-4 shrink-0 text-slate-500" aria-hidden="true" />
    <div className="min-w-0 flex-1">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium text-slate-950">{label}</p>
        {status}
      </div>
      {children}
    </div>
  </div>
);

const StatusPill = ({ tone, children }) => {
  const tones = {
    good: 'border-emerald-200 bg-emerald-50 text-emerald-800',
    bad: 'border-red-200 bg-red-50 text-red-800',
    neutral: 'border-slate-200 bg-slate-50 text-slate-700',
  };
  return <span className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${tones[tone]}`}>{children}</span>;
};

/**
 * The screen a candidate sees before the timer starts: the rules, a camera
 * check, and consent. Nothing here starts the assessment; only onStart does.
 */
const AssessmentLobby = ({ verification, onStart, starting = false, startError = '' }) => {
  const proctored = Boolean(verification.proctoring_enabled);
  const durationMinutes = Number(verification.duration_minutes) || 60;
  const sections = Array.isArray(verification.sections) ? verification.sections : [];
  const hasCoding = sections.some(({ key }) => key === 'coding');
  // The candidate's own time zone, whatever zone the invitation used.
  const scheduledFor = formatLocalDateTime(verification.scheduled_time, { withYear: true });

  const [receivedAt] = useState(() => Date.now());
  const [now, setNow] = useState(() => Date.now());
  const opensAt = receivedAt + (Number(verification.start_window?.opens_in_seconds) || 0) * 1000;
  const closesAt = verification.start_window?.closes_in_seconds == null
    ? Infinity
    : receivedAt + Number(verification.start_window.closes_in_seconds) * 1000;
  // An assessment that already started (shown here only to record missing
  // rules) can be resumed at any time, so it has no window to wait for.
  const windowState = verification.already_started
    ? 'open'
    : now < opensAt ? 'early' : now >= closesAt ? 'closed' : 'open';

  const [camera, setCamera] = useState({ status: 'idle', problem: null });
  const [accepted, setAccepted] = useState(false);
  const streamRef = useRef(null);
  const videoRef = useRef(null);
  const mountedRef = useRef(true);

  useEffect(() => {
    if (windowState === 'closed') return undefined;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [windowState]);

  const stopCamera = useCallback(() => {
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
  }, []);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      stopCamera();
    };
  }, [stopCamera]);

  useEffect(() => {
    const video = videoRef.current;
    if (camera.status !== 'ready' || !video || !streamRef.current) return;
    video.srcObject = streamRef.current;
    const playing = video.play?.();
    playing?.catch?.(() => {});
  }, [camera.status]);

  const checkCamera = async () => {
    stopCamera();
    // Browsers leave mediaDevices undefined on pages that are not served over HTTPS.
    if (!navigator.mediaDevices?.getUserMedia) {
      setCamera({ status: 'error', problem: describeCameraError({ name: 'NotSupportedError' }) });
      return;
    }
    setCamera({ status: 'checking', problem: null });
    try {
      const stream = await navigator.mediaDevices.getUserMedia(LOBBY_CAMERA);
      if (!mountedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }
      stream.getVideoTracks?.().forEach((track) => {
        track.addEventListener?.('ended', () => {
          if (streamRef.current !== stream) return;
          streamRef.current = null;
          setCamera({ status: 'error', problem: describeCameraError({ name: 'NotReadableError' }) });
        });
      });
      streamRef.current = stream;
      setCamera({ status: 'ready', problem: null });
    } catch (error) {
      if (mountedRef.current) setCamera({ status: 'error', problem: describeCameraError(error) });
    }
  };

  const cameraReady = !proctored || camera.status === 'ready';
  const canStart = windowState === 'open' && cameraReady && accepted && !starting;

  let hint = `Your ${durationMinutes}-minute timer starts when you select Start assessment.`;
  if (windowState === 'early') {
    hint = `Start opens at ${formatClockTime(opensAt)}, in ${formatWaitTime((opensAt - now) / 1000)}. You can check your camera now.`;
  } else if (windowState === 'closed') {
    hint = 'The start window has closed. Contact your recruiter to reschedule.';
  } else if (!cameraReady) {
    hint = 'Check your camera to continue.';
  } else if (!accepted) {
    hint = 'Accept the rules to continue.';
  }

  return (
    <main className="min-h-screen bg-slate-50 px-4 py-10 text-slate-950 sm:px-6">
      <div className="mx-auto max-w-3xl">
        <Logo size="large" />

        <header className="mt-8">
          <p className="text-xs font-medium uppercase tracking-[0.14em] text-slate-500">Before you start</p>
          <h1 className="mt-1 text-3xl font-semibold tracking-tight">
            Welcome{verification.candidate_name ? `, ${verification.candidate_name}` : ''}
          </h1>
          <p className="mt-2 text-sm leading-6 text-slate-600">
            Read the rules, check your camera, then start when you are ready. Opening this page does not start the timer.
          </p>
          {scheduledFor && (
            <p className="mt-3 inline-flex items-center gap-2 rounded-lg border border-slate-200 bg-white px-3 py-1.5 text-sm text-slate-700">
              <CalendarClock className="h-4 w-4 text-slate-500" aria-hidden="true" />
              Scheduled for {scheduledFor} (your time)
            </p>
          )}
        </header>

        <section className="mt-8 rounded-xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7" aria-labelledby="lobby-rules-heading">
          <h2 id="lobby-rules-heading" className="text-lg font-semibold tracking-tight">Assessment rules</h2>
          <ul className="mt-5 space-y-5">
            <Rule icon={Clock3} title={`${durationMinutes} minutes`}>
              The timer starts when you select Start assessment and keeps running if you close or reload this page.
              When time runs out, your saved answers are submitted automatically.
            </Rule>
            {sections.length > 0 && (
              <Rule icon={BookOpen} title={`${sections.length} ${sections.length === 1 ? 'section' : 'sections'}`}>
                <ul className="space-y-1" aria-label="Assessment sections">
                  {sections.map(({ key, count }) => {
                    const copy = SECTION_COPY[key];
                    if (!copy) return null;
                    return (
                      <li key={key}>
                        <span className="font-medium text-slate-800">{copy.label}:</span> {count} {count === 1 ? copy.one : copy.many}
                      </li>
                    );
                  })}
                </ul>
              </Rule>
            )}
            <Rule icon={Check} title="Answers save as you go">
              Each multiple-choice and work-style answer is saved when you choose it.
              {hasCoding ? ' Save your code with Save solution; code you have not saved is saved for you when you submit.' : ''}
            </Rule>
            {proctored ? (
              <Rule icon={Video} title="Camera proctoring">
                Your camera is shared live with a proctor from the hiring team for the whole assessment. Your microphone is not used.
                Your browser also checks that your face is in view: no face for a few seconds, or more than one face, is
                recorded with a snapshot from your camera.
              </Rule>
            ) : (
              <Rule icon={VideoOff} title="No camera">
                This assessment does not use your camera.
              </Rule>
            )}
            <Rule icon={MonitorSmartphone} title="Stay on this tab">
              Leaving this tab is recorded{proctored ? ' with a snapshot from your camera' : ''}, and so are switching to another
              window, copying, cutting or pasting text, and camera interruptions. For copy and paste, only the action, where it
              happened and the length of the text are recorded, never the text itself. The hiring team reviews these events;
              they do not end your assessment.
            </Rule>
            <Rule icon={ShieldCheck} title="Work on your own">
              Answer without help from anyone else, and do not share the questions.
            </Rule>
          </ul>
        </section>

        <section className="mt-6 rounded-xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7" aria-labelledby="lobby-check-heading">
          <h2 id="lobby-check-heading" className="text-lg font-semibold tracking-tight">System check</h2>
          <div className="mt-5 space-y-5">
            <CheckRow icon={Wifi} label="Connection" status={<StatusPill tone="good">Connected</StatusPill>} />

            {proctored ? (
              <CheckRow
                icon={Video}
                label="Camera"
                status={(
                  <span aria-live="polite">
                    {camera.status === 'ready' && <StatusPill tone="good">Working</StatusPill>}
                    {camera.status === 'error' && <StatusPill tone="bad">Not working</StatusPill>}
                    {camera.status === 'checking' && <StatusPill tone="neutral">Checking</StatusPill>}
                    {camera.status === 'idle' && <StatusPill tone="neutral">Not checked</StatusPill>}
                  </span>
                )}
              >
                {camera.status === 'ready' && (
                  <div className="mt-3 aspect-video w-full max-w-xs overflow-hidden rounded-lg bg-slate-950">
                    <video
                      ref={videoRef}
                      muted
                      playsInline
                      className="h-full w-full object-cover [transform:scaleX(-1)]"
                      aria-label="Your camera preview"
                    />
                  </div>
                )}
                {camera.status === 'error' && camera.problem && (
                  <div className="mt-3 rounded-lg border border-red-200 bg-red-50 p-4" role="alert">
                    <p className="flex items-center gap-2 text-sm font-medium text-red-900">
                      <AlertTriangle className="h-4 w-4 shrink-0" aria-hidden="true" />
                      {camera.problem.title}
                    </p>
                    <ol className="mt-2 list-decimal space-y-1 pl-9 text-sm leading-6 text-red-900">
                      {camera.problem.steps.map((step) => <li key={step}>{step}</li>)}
                    </ol>
                  </div>
                )}
                <p className="mt-2 text-xs leading-5 text-slate-500">
                  The preview stays on this device. Sharing with the proctor begins only when you start.
                </p>
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="mt-3"
                  onClick={checkCamera}
                  disabled={camera.status === 'checking'}
                >
                  {camera.status === 'checking' && <LoaderCircle className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />}
                  {camera.status === 'idle' ? 'Check camera' : 'Check camera again'}
                </Button>
              </CheckRow>
            ) : null}
          </div>
        </section>

        <section className="mt-6 rounded-xl border border-slate-200 bg-white p-5 shadow-sm sm:p-7" aria-label="Start the assessment">
          <label className="flex cursor-pointer items-start gap-3 text-sm leading-6 text-slate-800">
            <input
              type="checkbox"
              checked={accepted}
              onChange={(event) => setAccepted(event.target.checked)}
              className="mt-1 h-4 w-4 shrink-0 rounded border-slate-300 accent-slate-950"
            />
            <span>
              {proctored
                ? 'I have read the rules and agree to camera proctoring and to the recording of the events described above.'
                : 'I have read the rules and agree to the recording of the events described above.'}
            </span>
          </label>

          {startError && (
            <p className="mt-4 flex items-start gap-2 rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-900" role="alert">
              <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
              {startError}
            </p>
          )}

          <div className="mt-5 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
            <p className="text-sm text-slate-600" aria-live="polite">{hint}</p>
            <Button
              type="button"
              size="lg"
              onClick={() => onStart(verification.rules_version)}
              disabled={!canStart}
              className="shrink-0"
            >
              {starting && <LoaderCircle className="mr-2 h-4 w-4 animate-spin" aria-hidden="true" />}
              Start assessment
            </Button>
          </div>
          {verification.rules_version && (
            <p className="mt-4 text-xs text-slate-600">Rules version {verification.rules_version}</p>
          )}
        </section>
      </div>
    </main>
  );
};

export default AssessmentLobby;
