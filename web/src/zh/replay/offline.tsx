import { createRoot } from 'react-dom/client';
import { ExampleReplay } from '../../replay/ReplayShell';
import '../../replay/replay.css';

const params = new URLSearchParams(location.search);
const language = params.get('lang') === 'en' || (!params.has('lang') && !navigator.language.startsWith('zh')) ? 'en' : 'zh';
const step = Number(params.get('step'));
createRoot(document.getElementById('root')!).render(
  <ExampleReplay standalone language={language} initial={Number.isSafeInteger(step) && step > 0 ? step : undefined}/>,
);
