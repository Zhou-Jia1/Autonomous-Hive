import { createRoot } from 'react-dom/client';
import { ExampleReplay } from './ReplayShell';
import './replay.css';

const params = new URLSearchParams(location.search);
const language = params.get('lang') === 'zh' ? 'zh' : 'en';
const step = Number(params.get('step'));
createRoot(document.getElementById('root')!).render(
  <ExampleReplay standalone language={language} initial={Number.isSafeInteger(step) && step > 0 ? step : undefined}/>,
);
