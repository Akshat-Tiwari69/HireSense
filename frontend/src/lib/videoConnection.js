// One live-video connection between a candidate and a staff viewer (#74), on the
// browser's own RTCPeerConnection. The caller carries the signals between the two.
//
// With a stream this side offers it. Without one it answers the first offer.
// onLost is called once when the connection fails, and never after close().

import { routeFromStats } from './proctoringVideo';

/** Returns { signal, close, route }. */
export const openVideoConnection = ({ stream = null, config, onSignal, onStream, onConnect, onLost }) => {
  let closed = false;
  let pc = null;

  const close = () => {
    closed = true;
    pc?.close();
  };
  const lose = () => {
    if (closed) return;
    close();
    onLost();
  };

  try {
    pc = new RTCPeerConnection(config);
  } catch {
    // Settings this browser does not accept, or no WebRTC at all.
    queueMicrotask(lose);
    return { signal: () => {}, close, route: async () => null };
  }

  // ICE candidates wait for the description they belong to, in both directions.
  let described = false;
  let outgoing = [];
  let incoming = [];
  const sendCandidate = (candidate) => onSignal({ type: 'candidate', candidate });
  // One candidate that does not work is normal; the connection tries the others.
  const addCandidate = (candidate) => pc.addIceCandidate(candidate).catch(() => {});

  const describe = async () => {
    await pc.setLocalDescription();
    if (closed) return;
    onSignal({ type: pc.localDescription.type, sdp: pc.localDescription.sdp });
    described = true;
    outgoing.forEach(sendCandidate);
    outgoing = [];
  };
  const accept = async (description) => {
    await pc.setRemoteDescription(description);
    if (closed) return;
    incoming.forEach(addCandidate);
    incoming = [];
    if (description.type === 'offer') await describe();
  };

  pc.onicecandidate = ({ candidate }) => {
    if (closed || !candidate?.candidate) return;
    const { sdpMid, sdpMLineIndex } = candidate;
    const plain = { candidate: candidate.candidate, sdpMid, sdpMLineIndex };
    if (described) sendCandidate(plain);
    else outgoing.push(plain);
  };
  pc.onconnectionstatechange = () => {
    if (closed) return;
    if (pc.connectionState === 'connected') onConnect();
    // 'disconnected' can recover by itself; the browser says 'failed' when it gives up.
    if (pc.connectionState === 'failed') lose();
  };
  pc.ontrack = ({ streams: [remote] }) => {
    if (!closed && remote) onStream?.(remote);
  };

  if (stream) {
    stream.getTracks().forEach((track) => pc.addTrack(track, stream));
    describe().catch(lose);
  }

  return {
    signal: (data) => {
      if (closed) return;
      if (data.type === 'offer' || data.type === 'answer') accept(data).catch(lose);
      else if (data.candidate) {
        if (pc.remoteDescription) addCandidate(data.candidate);
        else incoming.push(data.candidate);
      }
    },
    close,
    /** 'relay', 'direct', or null when the browser cannot tell. */
    route: async () => {
      try {
        return routeFromStats([...(await pc.getStats()).values()]);
      } catch {
        return null;
      }
    },
  };
};
