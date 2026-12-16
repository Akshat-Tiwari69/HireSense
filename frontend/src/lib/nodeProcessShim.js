// simple-peer's stream library calls Node's process.nextTick, which browsers
// do not have. Without it, destroying a video connection threw before its
// RTCPeerConnection was closed, so video kept flowing to a viewer who had left.
// Import this before simple-peer.

export const installNextTick = (scope) => {
  const processShim = scope.process || (scope.process = { env: {}, browser: true });
  if (typeof processShim.nextTick !== 'function') {
    processShim.nextTick = (callback, ...args) => queueMicrotask(() => callback(...args));
  }
};

installNextTick(globalThis);
