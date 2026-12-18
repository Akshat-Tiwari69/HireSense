import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useFaceDetection } from './useFaceDetection';

const mediapipe = vi.hoisted(() => ({
  faces: 1,
  failLoad: false,
  detector: null,
  options: null,
  basePath: null,
}));

vi.mock('@mediapipe/tasks-vision', () => ({
  FilesetResolver: {
    forVisionTasks: async (basePath) => {
      mediapipe.basePath = basePath;
      return { basePath };
    },
  },
  FaceDetector: {
    createFromOptions: async (_fileset, options) => {
      if (mediapipe.failLoad) throw new Error('WebAssembly is blocked');
      mediapipe.options = options;
      mediapipe.detector = {
        detectForVideo: vi.fn(() => ({ detections: Array.from({ length: mediapipe.faces }, () => ({})) })),
        close: vi.fn(),
      };
      return mediapipe.detector;
    },
  },
}));

// A playing camera preview: each sample sees a new frame.
const playingVideo = () => {
  let frame = 0;
  return {
    readyState: 4,
    videoWidth: 640,
    get currentTime() {
      frame += 1;
      return frame;
    },
  };
};

const settle = () => act(async () => {
  await vi.advanceTimersByTimeAsync(0);
});

const seconds = (count) => act(async () => {
  await vi.advanceTimersByTimeAsync(count * 1000);
});

describe('useFaceDetection', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    Object.assign(mediapipe, { faces: 1, failLoad: false, detector: null, options: null, basePath: null });
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('stays idle until it is enabled', () => {
    const videoRef = { current: playingVideo() };
    const { result } = renderHook(() => useFaceDetection(videoRef, false, vi.fn()));
    expect(result.current).toBe('idle');
    expect(mediapipe.detector).toBeNull();
  });

  it('loads the self-hosted detector and reports a face that stays away', async () => {
    const onEvent = vi.fn();
    const videoRef = { current: playingVideo() };
    const { result } = renderHook(() => useFaceDetection(videoRef, true, onEvent));
    expect(result.current).toBe('loading');

    await settle();
    expect(result.current).toBe('running');
    expect(mediapipe.basePath).toBe('/mediapipe');
    expect(mediapipe.options).toMatchObject({
      baseOptions: { modelAssetPath: '/models/blaze_face_short_range.tflite', delegate: 'CPU' },
      runningMode: 'VIDEO',
    });

    await seconds(3);
    expect(mediapipe.detector.detectForVideo).toHaveBeenCalledTimes(3);
    expect(onEvent).not.toHaveBeenCalled();

    mediapipe.faces = 0;
    await seconds(8);
    expect(onEvent).toHaveBeenCalledTimes(1);
    expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'no_face', severity: 'high' }));
  });

  it('reports more than one face', async () => {
    const onEvent = vi.fn();
    const videoRef = { current: playingVideo() };
    renderHook(() => useFaceDetection(videoRef, true, onEvent));
    await settle();

    mediapipe.faces = 2;
    await seconds(6);
    expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'multiple_faces', faceCount: 2 }));
  });

  it('does not count a hidden page, a frozen frame or a preview that is not ready as no face', async () => {
    const onEvent = vi.fn();
    const frozen = { readyState: 4, videoWidth: 640, currentTime: 5 };
    const videoRef = { current: frozen };
    mediapipe.faces = 0;
    renderHook(() => useFaceDetection(videoRef, true, onEvent));
    await settle();

    await seconds(10);
    // One sample of the frozen frame, then nothing new to look at.
    expect(mediapipe.detector.detectForVideo).toHaveBeenCalledTimes(1);

    videoRef.current = { readyState: 1, videoWidth: 0, currentTime: 0 };
    await seconds(10);
    expect(mediapipe.detector.detectForVideo).toHaveBeenCalledTimes(1);

    videoRef.current = playingVideo();
    const visibility = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    await seconds(10);
    visibility.mockRestore();
    expect(mediapipe.detector.detectForVideo).toHaveBeenCalledTimes(1);
    expect(onEvent).not.toHaveBeenCalled();
  });

  it('starts a new count after a detector error', async () => {
    const onEvent = vi.fn();
    const videoRef = { current: playingVideo() };
    mediapipe.faces = 0;
    renderHook(() => useFaceDetection(videoRef, true, onEvent));
    await settle();

    await seconds(4);
    mediapipe.detector.detectForVideo.mockImplementationOnce(() => {
      throw new Error('frame dropped');
    });
    await seconds(4);
    // The error reset the count, so five seconds have not yet passed again.
    expect(onEvent).not.toHaveBeenCalled();
    await seconds(3);
    expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'no_face' }));
  });

  it('says once when the detector cannot start', async () => {
    const onEvent = vi.fn();
    const videoRef = { current: playingVideo() };
    mediapipe.failLoad = true;
    const { result } = renderHook(() => useFaceDetection(videoRef, true, onEvent));
    await settle();

    expect(result.current).toBe('unavailable');
    expect(onEvent).toHaveBeenCalledTimes(1);
    expect(onEvent).toHaveBeenCalledWith(expect.objectContaining({ type: 'face_detection_unavailable', severity: 'low' }));
  });

  it('closes the detector and stops sampling when turned off', async () => {
    const onEvent = vi.fn();
    const videoRef = { current: playingVideo() };
    const { result, rerender } = renderHook(
      ({ enabled }) => useFaceDetection(videoRef, enabled, onEvent),
      { initialProps: { enabled: true } },
    );
    await settle();
    const { detector } = mediapipe;

    rerender({ enabled: false });
    expect(result.current).toBe('idle');
    expect(detector.close).toHaveBeenCalledTimes(1);
    await seconds(5);
    expect(detector.detectForVideo).not.toHaveBeenCalled();
  });

  it('closes a detector that finishes loading after it was turned off', async () => {
    const videoRef = { current: playingVideo() };
    const onEvent = vi.fn();
    const { rerender } = renderHook(
      ({ enabled }) => useFaceDetection(videoRef, enabled, onEvent),
      { initialProps: { enabled: true } },
    );
    rerender({ enabled: false });
    await settle();

    expect(mediapipe.detector.close).toHaveBeenCalledTimes(1);
    await seconds(5);
    expect(mediapipe.detector.detectForVideo).not.toHaveBeenCalled();
  });
});
