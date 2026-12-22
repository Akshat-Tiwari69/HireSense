import { useEffect, useState } from 'react';

import { api } from '../services/api';

// The backend advertises DEMO_MODE on its liveness endpoint. null until it has answered.
export const useDemoMode = () => {
  const [demoMode, setDemoMode] = useState(null);

  useEffect(() => {
    let active = true;
    api.get('/api/health')
      .then(({ data }) => { if (active) setDemoMode(data?.demo_mode === true); })
      .catch(() => {});
    return () => { active = false; };
  }, []);

  return demoMode;
};
