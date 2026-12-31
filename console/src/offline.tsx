import '@fontsource/space-grotesk/400.css';
import '@fontsource/space-grotesk/500.css';
import '@fontsource/space-grotesk/600.css';
import '@fontsource/space-grotesk/700.css';
import '@fontsource/ibm-plex-mono/400.css';
import '@fontsource/ibm-plex-mono/500.css';
import '@fontsource/ibm-plex-mono/600.css';
import './styles/tokens.css';
import './styles/app.css';

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { Showcase } from './Showcase';
import { HiveHub, HubContext } from './state/hub';
import { useUi } from './state/stores';
import { MockTransport } from './transport/MockTransport';

// Offline mode never reads a connection URL, even if it appears in the query.
useUi.setState(s => ({
  settings: { ...s.settings, sound: false, theme: 'night', director: false, workload: 3, simSpeed: 1 },
  simPaused: matchMedia('(prefers-reduced-motion: reduce)').matches,
}));
const transport = new MockTransport({
  seed: 27, clusterName: 'Autonomous Hive', autoObjectives: 3, replayOpening: true,
});
const hub = new HiveHub(transport);
createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <HubContext.Provider value={hub}>
      <Showcase />
    </HubContext.Provider>
  </StrictMode>,
);
hub.start();
