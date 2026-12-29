import { useEffect, useState } from 'react';
import type { ReactNode } from 'react';
import { Hexagon, Languages } from 'lucide-react';
import { Player } from './Player';
import { example } from './labels';
import type { Lang, Story } from './model';

export function ReplayShell({ data, lang, setLang, actions, sample, partial, initial, children }: {
  data?: Story; lang: Lang; setLang: (next: Lang) => void; actions?: ReactNode; sample: boolean;
  partial?: boolean; initial?: number; children?: ReactNode;
}) {
  const zh = lang === 'zh';
  const title = data?.task.title ?? (zh ? '任务复盘' : 'Mission replay');
  useEffect(() => {
    document.documentElement.lang = zh ? 'zh-CN' : 'en';
    document.title = title + (zh ? ' · 蜂巢复盘' : ' · Hive Replay');
    document.body.classList.add('hive-replay');
    return () => document.body.classList.remove('hive-replay');
  }, [zh,title]);
  return <main className="hr">
    <header className="hr-top">
      <div className="hr-logo"><span><Hexagon/><Hexagon/></span> HIVE <i>/</i>
        <h1>{zh ? '任务复盘' : 'Mission replay'}</h1>
      </div>
      <nav>{actions}
        <button title={zh ? 'Switch to English' : '切换为中文'} onClick={() => setLang(zh ? 'en' : 'zh')}>
          <Languages/>{zh ? 'EN' : '中文'}
        </button>
      </nav>
    </header>
    {data && <div className="hr-title">
      <h2>{title}</h2>
      {sample ? <span className="hr-tag">{zh ? '演练示例 · 无需密钥' : 'Example · No API key'}</span>
        : <span className="hr-tag">{zh ? '目标' : 'Goal'} V{data.task.goal_version ?? '–'} · {zh ? '规则' : 'Policy'} V{data.task.policy_version ?? '–'}</span>}
    </div>}
    {children}
    {!!data?.frames.length && <Player data={data} lang={lang} sample={sample} partial={!!partial} initial={initial}/>}
  </main>;
}

export function ExampleReplay({ standalone = false, initial, language = 'zh' }: {
  standalone?: boolean; initial?: number; language?: Lang;
}) {
  const [lang,setLang] = useState<Lang>(language);
  return <ReplayShell data={example(lang)} sample lang={lang} setLang={setLang} initial={initial}
    actions={!standalone && <><a href="/console/">{lang === 'zh' ? '返回大屏' : 'Console'}</a>
      <a href="report.html">{lang === 'zh' ? '报告中心' : 'Reports'}</a></>}/>;
}
