import { useEffect, useState } from 'react';
import { Eye, Loader2 } from 'lucide-react';

import { Button } from '../ui/button';
import { api } from '../../services/api';

// The image kept with an integrity event. It is fetched with the signed-in
// user's credentials only when asked for, because the route checks who may see it.
const EvidenceImage = ({ screenshotUrl }) => {
  const [requested, setRequested] = useState(false);
  const [objectUrl, setObjectUrl] = useState(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!requested) return undefined;

    let active = true;
    let createdUrl = null;
    setFailed(false);
    setObjectUrl(null);

    api.get(screenshotUrl, { responseType: 'blob' })
      .then((response) => {
        if (!active) return;
        createdUrl = URL.createObjectURL(response.data);
        setObjectUrl(createdUrl);
      })
      .catch(() => {
        if (active) setFailed(true);
      });

    return () => {
      active = false;
      if (createdUrl) URL.revokeObjectURL(createdUrl);
    };
  }, [requested, screenshotUrl]);

  if (!requested) {
    return (
      <Button type="button" size="sm" variant="outline" onClick={() => setRequested(true)}>
        <Eye aria-hidden="true" />
        Load evidence
      </Button>
    );
  }

  if (failed) {
    return (
      <div className="flex h-24 w-36 flex-col items-center justify-center rounded-lg border border-slate-200 bg-slate-50 px-3 text-center">
        <p className="text-xs text-slate-500">Evidence unavailable</p>
        <button
          type="button"
          className="mt-1 text-xs font-semibold text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          onClick={() => setRequested(false)}
        >
          Try again
        </button>
      </div>
    );
  }

  if (!objectUrl) {
    return (
      <div className="flex h-24 w-36 items-center justify-center gap-2 rounded-lg border border-slate-200 bg-slate-50 text-xs text-slate-500" aria-live="polite">
        <Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" aria-hidden="true" />
        Loading
      </div>
    );
  }

  return (
    <button
      type="button"
      className="h-24 w-36 overflow-hidden rounded-lg border border-slate-300 bg-slate-950 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
      onClick={() => window.open(objectUrl, '_blank', 'noopener,noreferrer')}
      aria-label="Open violation evidence in a new tab"
    >
      <img src={objectUrl} alt="Captured integrity event" className="h-full w-full object-cover" />
    </button>
  );
};

export default EvidenceImage;
