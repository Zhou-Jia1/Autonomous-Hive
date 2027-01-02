import { useRef } from 'react';
import { Icon } from './Icon';
import './platform-menu.css';

type Destination = readonly [href: string, english: string, chinese: string, hint: string, zhHint: string];
const workspaces: Destination[] = [
  ['/assistant/', 'Digital assistant', '数字助理', 'Private sessions, tools and memory', '私人会话、工具和记忆'],
  ['/work-screen/', 'Work screen', '工作大屏', 'See assignments and their outcomes', '追踪任务、交接与结果'],
  ['/legacy/', 'Workspace', '任务工作台', 'Configure tools, models and grants', '管理模型、工具与授权'],
  ['/report/', 'Reports', '报告中心', 'Read deliveries and replay decisions', '阅读交付物与回放决策'],
  ['/platform/', 'Operations', '协同平台', 'Open your organization and business apps', '以真实账号进入组织与业务应用'],
  ['/enterprise', 'Enterprise', '企业工作台', 'Records, approvals and business flows', '台账、审批和业务流程'],
  ['/legacy/coding.html', 'Coding', '编码工作台', 'Follow builds, tests and code reviews', '查看构建、测试和代码复核'],
  ['/security/', 'Security', '安全测试', 'Review scoped checks and evidence', '查看范围内的防御检查和证据'],
];

const translated: Record<string, string> = {
  '/legacy/': '/legacy/zh-index.html',
  '/report/': '/legacy/zh-report.html',
  '/work-screen/': '/legacy/zh-work-screen.html',
  '/legacy/coding.html': '/legacy/zh-coding.html',
};

export function PlatformMenu({ zh = false }: { zh?: boolean }) {
  const picker = useRef<HTMLDialogElement>(null);
  const label = zh ? '全部应用' : 'Apps';
  return <>
    <button type="button" className="btn hive-launcher" title={label} aria-label={label}
      aria-haspopup="dialog" onClick={() => picker.current?.showModal()}>
      <Icon name="layers" size={17} />
      <span>{label}</span>
    </button>
    <dialog className="hive-picker" ref={picker} aria-labelledby="hive-picker-title"
      onKeyDown={event => event.stopPropagation()}
      onClick={event => { if (event.target === event.currentTarget) picker.current?.close(); }}>
      <div className="hive-picker-inner">
        <header>
          <h2 id="hive-picker-title">{zh ? '蜂巢应用' : 'Hive apps'}</h2>
          <button type="button" className="icon-btn" aria-label={zh ? '关闭' : 'Close'}
            onClick={() => picker.current?.close()}><Icon name="close" /></button>
        </header>
        <nav>
          {workspaces.map(([href, en, cn, help, zhHelp]) =>
            <section key={href}>
              <a href={zh ? translated[href] ?? href : href}>{zh ? cn : en}</a>
              <span>{zh ? zhHelp : help}</span>
            </section>)}
        </nav>
        <footer>
          <a href="/enterprise#tool-bridge">{zh ? 'AI 业务工具授权' : 'Business tool permissions'}</a>
          <a href={zh ? '/console/' : '/console/zh/'} lang={zh ? 'en' : 'zh-CN'}>
            {zh ? 'English console' : '中文控制台'}
          </a>
        </footer>
      </div>
    </dialog>
  </>;
}

