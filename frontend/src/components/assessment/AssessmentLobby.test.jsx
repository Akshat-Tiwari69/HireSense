import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import AssessmentLobby from './AssessmentLobby';

const verification = (overrides = {}) => ({
  candidate_name: 'Ada Candidate',
  scheduled_time: '2026-12-14T10:00:00+00:00',
  duration_minutes: 60,
  proctoring_enabled: true,
  rules_version: '2026-12-14',
  start_window: { opens_in_seconds: 0, closes_in_seconds: 40 * 60 },
  sections: [
    { key: 'knowledge', count: 10 },
    { key: 'coding', count: 1 },
    { key: 'workstyle', count: 3 },
  ],
  ...overrides,
});

const fakeStream = () => {
  const track = { stop: vi.fn(), addEventListener: vi.fn() };
  return {
    track,
    stream: { getTracks: () => [track], getVideoTracks: () => [track] },
  };
};

const startButton = () => screen.getByRole('button', { name: 'Start assessment' });
const acceptRules = () => fireEvent.click(screen.getByRole('checkbox'));

describe('AssessmentLobby', () => {
  let getUserMedia;

  beforeEach(() => {
    getUserMedia = vi.fn();
    Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia }, configurable: true });
    vi.spyOn(window.HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    delete navigator.mediaDevices;
  });

  it('explains the rules before anything starts', () => {
    const onStart = vi.fn();
    render(<AssessmentLobby verification={verification()} onStart={onStart} />);

    expect(screen.getByRole('heading', { name: 'Welcome, Ada Candidate' })).toBeInTheDocument();
    expect(screen.getByText(/Opening this page does not start the timer/)).toBeInTheDocument();
    expect(screen.getByText('60 minutes')).toBeInTheDocument();
    expect(screen.getByText(/keeps running if you close or reload this page/)).toBeInTheDocument();
    const sections = screen.getByRole('list', { name: 'Assessment sections' });
    expect(sections).toHaveTextContent('Knowledge: 10 multiple-choice questions');
    expect(sections).toHaveTextContent('Practical exercise: 1 coding problem');
    expect(sections).toHaveTextContent('Work style: 3 scenarios');
    expect(screen.getByText(/Your microphone is not used/)).toBeInTheDocument();
    expect(screen.getByText(/Leaving this tab is recorded with a snapshot from your camera/)).toBeInTheDocument();
    // Every check the page runs is named before the candidate agrees (#54).
    expect(screen.getByText(/checks that your face is in view: no face for a few seconds, or more than one face/))
      .toBeInTheDocument();
    expect(screen.getByText(/switching to another\s+window, copying, cutting or pasting text, and camera interruptions/))
      .toBeInTheDocument();
    expect(screen.getByText(/never the text itself/)).toBeInTheDocument();
    expect(screen.getByText('Rules version 2026-12-14')).toBeInTheDocument();
    expect(startButton()).toBeDisabled();
    expect(screen.getByText('Check your camera to continue.')).toBeInTheDocument();
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(onStart).not.toHaveBeenCalled();
  });

  it('starts only after a working camera and accepted rules', async () => {
    const { stream, track } = fakeStream();
    getUserMedia.mockResolvedValue(stream);
    const onStart = vi.fn();
    const { unmount } = render(<AssessmentLobby verification={verification()} onStart={onStart} />);

    fireEvent.click(screen.getByRole('button', { name: 'Check camera' }));

    expect(await screen.findByText('Working')).toBeInTheDocument();
    expect(screen.getByLabelText('Your camera preview')).toBeInTheDocument();
    expect(getUserMedia).toHaveBeenCalledWith(expect.objectContaining({ audio: false }));
    expect(startButton()).toBeDisabled();
    expect(screen.getByText('Accept the rules to continue.')).toBeInTheDocument();

    acceptRules();
    expect(startButton()).toBeEnabled();
    fireEvent.click(startButton());
    expect(onStart).toHaveBeenCalledWith('2026-12-14');

    // Leaving the lobby turns the preview camera off.
    unmount();
    expect(track.stop).toHaveBeenCalled();
  });

  it('shows recovery steps when camera access is denied', async () => {
    getUserMedia.mockRejectedValueOnce(Object.assign(new Error('denied'), { name: 'NotAllowedError' }));
    render(<AssessmentLobby verification={verification()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Check camera' }));

    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Camera access is blocked');
    expect(alert).toHaveTextContent(/Allow camera access for this site/);
    expect(screen.getByText('Not working')).toBeInTheDocument();
    acceptRules();
    expect(startButton()).toBeDisabled();

    getUserMedia.mockResolvedValueOnce(fakeStream().stream);
    fireEvent.click(screen.getByRole('button', { name: 'Check camera again' }));
    expect(await screen.findByText('Working')).toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
    expect(startButton()).toBeEnabled();
  });

  it('explains a browser that cannot share a camera', async () => {
    delete navigator.mediaDevices;
    render(<AssessmentLobby verification={verification()} onStart={vi.fn()} />);

    fireEvent.click(screen.getByRole('button', { name: 'Check camera' }));

    expect(await screen.findByRole('alert')).toHaveTextContent("This browser can't share a camera");
  });

  it('unlocks Start when the start window opens', () => {
    vi.useFakeTimers();
    const onStart = vi.fn();
    render(
      <AssessmentLobby
        verification={verification({
          proctoring_enabled: false,
          start_window: { opens_in_seconds: 90, closes_in_seconds: 90 + 60 * 60 },
        })}
        onStart={onStart}
      />,
    );

    expect(screen.getByText('This assessment does not use your camera.')).toBeInTheDocument();
    expect(screen.queryByText(/checks that your face is in view/)).not.toBeInTheDocument();
    expect(screen.getByText(/Leaving this tab is recorded, and so are switching to another/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Check camera' })).not.toBeInTheDocument();
    acceptRules();
    expect(startButton()).toBeDisabled();
    expect(screen.getByText(/Start opens at .+, in 2 min\./)).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(91 * 1000);
    });

    expect(startButton()).toBeEnabled();
    fireEvent.click(startButton());
    expect(onStart).toHaveBeenCalledWith('2026-12-14');
  });

  it('says when the start window has closed', () => {
    render(
      <AssessmentLobby
        verification={verification({ proctoring_enabled: false, start_window: { opens_in_seconds: 0, closes_in_seconds: 0 } })}
        onStart={vi.fn()}
      />,
    );

    acceptRules();
    expect(startButton()).toBeDisabled();
    expect(screen.getByText(/start window has closed/)).toBeInTheDocument();
  });

  it('shows why a start failed and keeps the button busy while starting', async () => {
    const { rerender } = render(
      <AssessmentLobby verification={verification({ proctoring_enabled: false })} onStart={vi.fn()} starting />,
    );
    acceptRules();
    expect(startButton()).toBeDisabled();

    rerender(
      <AssessmentLobby
        verification={verification({ proctoring_enabled: false })}
        onStart={vi.fn()}
        startError="The assessment rules have been updated. Reload this page to review them before you start."
      />,
    );

    await waitFor(() => expect(startButton()).toBeEnabled());
    expect(screen.getByRole('alert')).toHaveTextContent(/Reload this page/);
  });
});
