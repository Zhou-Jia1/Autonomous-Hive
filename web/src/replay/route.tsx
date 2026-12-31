import { MissionReplay } from './MissionReplay';
import { ExampleReplay } from './ReplayShell';
import './replay.css';

export default function ReplayRoute({ params }: { params: URLSearchParams }) {
  const taskId = params.get('replay');
  const language = params.get('lang') === 'zh' ? 'zh' : 'en';
  const step = Number(params.get('step'));
  const initial = Number.isSafeInteger(step) && step > 0 ? step : undefined;
  // An inaccessible real mission must never silently fall back to a sample.
  return taskId ? <MissionReplay key={taskId} taskId={taskId} language={language}/> :
    <ExampleReplay language={language} initial={initial}/>;
}
