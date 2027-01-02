import '@fontsource/space-grotesk/400.css';
import '@fontsource/space-grotesk/500.css';
import '@fontsource/space-grotesk/600.css';
import '@fontsource/space-grotesk/700.css';
import '@fontsource/ibm-plex-mono/400.css';
import '@fontsource/ibm-plex-mono/500.css';
import '@fontsource/ibm-plex-mono/600.css';
import '../styles/tokens.css';
import './styles/app.css';

import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { App } from './App';
import { HiveHub, HubContext } from './state/hub';
import { useUi } from './state/stores';
import { createTransport } from './transport/createTransport';

// Audio never starts on its own; the viewer opts in each session.
useUi.setState((s) => ({ settings: { ...s.settings, sound: false } }));
document.documentElement.dataset.theme = useUi.getState().settings.theme;

const { transport, warning } = createTransport(location.search);
const hub = new HiveHub(transport);
if (import.meta.env.DEV) (window as unknown as { __hub: HiveHub }).__hub = hub;

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <HubContext.Provider value={hub}>
      <App warning={warning} />
    </HubContext.Provider>
  </StrictMode>,
);

hub.start();
