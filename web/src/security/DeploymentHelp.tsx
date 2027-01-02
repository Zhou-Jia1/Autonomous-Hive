import { useRef, useState } from "react";
import { Activity, ArrowUpRight, BookOpen, ChevronDown, Copy, Search } from "lucide-react";
import { deliveryPreference as preference } from "../assistant/delivery-preference";
import "./deployment-help.css";

const groups = ["下载与发布包", "安装与桌面启动", "助理设置", "服务与授权"] as const;
type HelpGroup = typeof groups[number];
type Symptom = {
  group: HelpGroup;
  title: string;
  keywords: string;
  action: string;
  evidence: string;
};

const symptoms: Symptom[] = [
  {
    group: "下载与发布包", title: "下载速度很慢或进度停住", keywords: "卡住 超时 网络 空间",
    action: "查看浏览器下载进度、目标磁盘剩余空间及组织代理状态。确认容量足够后，从原发布渠道恢复下载。",
    evidence: "下载进度显示完成，文件大小与发布方清单一致，并通过发布方提供的摘要校验。",
  },
  {
    group: "下载与发布包", title: "发布链接返回 404", keywords: "找不到文件 版本 链接过期",
    action: "在组织认可的发布目录里核对版本、文件名和平台。若版本已下架，请发布负责人确认当前受支持的替代版本。",
    evidence: "记录实际采用的版本、文件名及发布清单，能从该清单定位已取得的文件。",
  },
  {
    group: "下载与发布包", title: "下载的包与操作系统或 CPU 不匹配", keywords: "zip dmg exe arm64 x64 amd64 windows linux 格式 架构",
    action: "查看目标设备的系统类型和处理器架构，在发布清单中选择相应包型。压缩包按该版本的发布说明解压。",
    evidence: "清单中的操作系统、CPU 架构、包型分别与设备和文件相符，校验后的包可以正常打开。",
  },
  {
    group: "下载与发布包", title: "下载安装包到一半中断", keywords: "断点 部分文件 哈希 摘要 sha256 损坏",
    action: "检查磁盘空间和下载任务记录，使用原渠道的续传功能或重新下载完整包。保留原发布清单用于比对。",
    evidence: "下载器显示成功，完整文件的 SHA-256 与可信发布清单逐字相同。",
  },
  {
    group: "安装与桌面启动", title: "Windows 显示发布者或安全保护提示", keywords: "SmartScreen 未知 签名 拦截",
    action: "暂停运行并查看文件属性中的数字签名、证书链和发布者名称。将实际提示交给组织的软件分发管理员核对。",
    evidence: "发布者、摘要和批准的发布清单一致，管理员已确认可采用的分发渠道。",
  },
  {
    group: "安装与桌面启动", title: "双击程序后没有窗口", keywords: "exe 没反应 闪退 日志",
    action: "核对操作系统及架构要求，在应用日志里查找此次启动的时间、错误代码和组件名。用组织提供的已知版本复核。",
    evidence: "程序打开且窗口可交互，或能把该次启动的错误定位到具体组件并交给维护方。",
  },
  {
    group: "安装与桌面启动", title: "安装中途报错", keywords: "权限不足 空间 路径 安装失败",
    action: "记录失败步骤和错误码，核对目标目录的剩余空间、当前账号写入权限及发布说明里的依赖。按安装器支持的恢复方式继续。",
    evidence: "安装器报告成功，目标目录的版本与预期一致，首次启动检查通过。",
  },
  {
    group: "安装与桌面启动", title: "桌面没有快捷方式", keywords: "图标 找不到入口 桌面图标",
    action: "网页部署可直接打开本页下方的助理工作台并加入书签。桌面包先在开始菜单查找发布清单中的应用名称，再固定快捷方式。",
    evidence: "通过保存的入口进入预期页面，刷新后仍能抵达登录页或已登录工作区。",
  },
  {
    group: "安装与桌面启动", title: "页面白屏或一直加载", keywords: "转圈 骨架屏 缓存 静态资源",
    action: "刷新页面并查看浏览器网络面板中首个失败的页面资源或接口。分别核对前端资源路径和同源 API 的响应码。",
    evidence: "页面主内容完成加载，至少一个只读操作成功，并能对应到这次操作的接口响应。",
  },
  {
    group: "安装与桌面启动", title: "提示缺少运行库", keywords: "依赖 runtime dll 缺组件",
    action: "记录提示中的组件名、版本和 CPU 架构，按发布说明从该组件官方或组织分发渠道安装匹配版本。",
    evidence: "重新启动后原缺失组件提示消失，并能打开应用主界面。",
  },
  {
    group: "助理设置", title: "找不到助理工作要求的设置入口", keywords: "提示词 自定义 偏好 指令",
    action: "进入助理工作台并登录，选择对应助理，打开“助理设置”中的“工作要求”。首次使用可点击“创建第一位助理”。",
    evidence: "保存后重新打开同一助理的设置，可以读回自己的工作要求。",
  },
  {
    group: "助理设置", title: "修改偏好后回复仍用旧格式", keywords: "没生效 提示词 旧样式",
    action: "检查当前会话选用的助理及其已保存的工作要求。保存后提交一条简短的新请求，比较新回复与要求。",
    evidence: "保存后提交的这次回复采用约定格式。已经提交的请求使用提交时的配置快照。",
  },
  {
    group: "助理设置", title: "粘贴工作要求后换行混乱", keywords: "格式 乱码 Markdown 提示词",
    action: "将内容按纯文本粘贴到“工作要求”，每行表达一个要求。可用下方的简体中文模板核对显示。",
    evidence: "保存并重开设置后，段落仍按原顺序排列，中文和换行均可正常阅读。",
  },
  {
    group: "服务与授权", title: "现有客户端连不上服务", keywords: "服务器 拒绝连接 端口 DNS 超时 代理",
    action: "与部署负责人核对服务地址、协议、端口和网络接入条件，再从使用端打开已知的健康入口。记录时间、响应码和请求标识。",
    evidence: "使用端能通过预期地址取得该服务的健康响应，响应显示对应发布版本。",
  },
  {
    group: "服务与授权", title: "登录时提示账号或密码不正确", keywords: "登录失败 凭据 401 身份认证",
    action: "检查登录环境和账号标识，从组织的账号恢复入口处理密码或锁定状态。向管理员提供请求标识与时间即可定位日志。",
    evidence: "本人账号完成一次登录，并能看到该账号所属的工作区。",
  },
  {
    group: "服务与授权", title: "同一操作反复要求授权", keywords: "弹窗 会话 Cookie 过期 重定向",
    action: "确认浏览器地址和登录域一致，检查会话有效期。重新登录后查看当前项目授权的期限和允许操作，必要时请授权人核对。",
    evidence: "在有效会话中连续打开同一项已授权的只读资源，均成功且没有重复跳转。",
  },
  {
    group: "服务与授权", title: "许可或项目授权被拒绝", keywords: "授权码无效 许可证 403 拒绝 到期",
    action: "核对产品、授权对象、期限及允许操作。商业许可请发行方核验，项目授权请项目负责人核验，分别记录答复时间和工单号。",
    evidence: "取得对应核验方的明确结论。拒绝记录为拒绝，尚无答复记录为待核验，通过时关联有效凭据的编号。",
  },
  {
    group: "服务与授权", title: "服务运行中但浏览器打不开工作台", keywords: "反向代理 路由 地址 TLS HTTPS 页面 502 503",
    action: "核对发布给用户的完整入口，从使用端检查证书、页面响应和同源接口。把首个失败环节交给负责网关或应用的维护人员。",
    evidence: "从使用端的正式入口可以打开主页面，登录后可执行一次有权限的只读操作。",
  },
];

export function findDeploymentSymptoms(query: string, group: HelpGroup | "" = "") {
  const terms = query.normalize("NFKC").toLowerCase().trim().split(/\s+/).filter(Boolean);
  return symptoms.filter(item => {
    if (group && item.group !== group) return false;
    const text = [item.group, item.title, item.keywords, item.action, item.evidence].join(" ").toLowerCase();
    return terms.every(term => text.includes(term));
  });
}

export default function DeploymentHelp() {
  const [query, setQuery] = useState("");
  const [group, setGroup] = useState<HelpGroup | "">("");
  const [copyStatus, setCopyStatus] = useState("");
  const searchField = useRef<HTMLInputElement>(null);
  const preferenceField = useRef<HTMLTextAreaElement>(null);
  const results = findDeploymentSymptoms(query, group);

  function clearFilters() {
    setQuery("");
    setGroup("");
    searchField.current?.focus();
  }

  async function copyPreference() {
    try {
      await navigator.clipboard.writeText(preference);
      setCopyStatus("已复制。可粘贴到助理设置中的“工作要求”。");
    } catch {
      preferenceField.current?.focus();
      preferenceField.current?.select();
      setCopyStatus("浏览器未能写入剪贴板。请复制已选中的模板。");
    }
  }

  return (
    <section className="deployment-help" aria-label="部署自助排障">
      <details className="deployment-help-guide">
        <summary className="deployment-help-heading">
          <BookOpen aria-hidden="true" />
          <strong>部署自助排障与助理设置</strong>
          <ChevronDown aria-hidden="true" className="deployment-help-chevron" />
        </summary>
        <div className="deployment-help-body">
          <div className="deployment-help-filters">
            <label>查找症状
              <span className="deployment-help-search">
                <Search aria-hidden="true" />
                <input ref={searchField} type="search" value={query} placeholder="输入症状或错误码，如白屏、401"
                  onChange={event => setQuery(event.currentTarget.value)} />
              </span>
            </label>
            <label>问题类型
              <select value={group} onChange={event => setGroup(event.currentTarget.value as HelpGroup | "")}>
                <option value="">全部类型</option>
                {groups.map(value => <option key={value}>{value}</option>)}
              </select>
            </label>
          </div>
          <div className="deployment-help-results">
            <p role="status">{results.length ? `找到 ${results.length} 个症状` : "没有匹配的症状。可尝试错误码，或改用其他关键词。"}</p>
            {(query || group) && <button type="button" onClick={clearFilters}>清除筛选</button>}
          </div>
          {groups.map(category => {
            const entries = results.filter(item => item.group === category);
            if (!entries.length) return null;
            return (
              <section key={category} className="deployment-help-group" aria-label={category}>
                <h3>{category}</h3>
                {entries.map(item => (
                  <details key={item.title} className="deployment-help-symptom">
                    <summary>
                      <span>{item.title}</span>
                      <ChevronDown aria-hidden="true" className="deployment-help-chevron" />
                    </summary>
                    <dl className="deployment-help-steps">
                      <div><dt>排查操作</dt><dd>{item.action}</dd></div>
                      <div className="deployment-help-evidence"><dt>核验依据</dt><dd>{item.evidence}</dd></div>
                    </dl>
                  </details>
                ))}
              </section>
            );
          })}
          <div className="deployment-help-resources">
            <div className="deployment-help-links">
              <a href="/assistant/">打开助理工作台<ArrowUpRight aria-hidden="true" /></a>
              <a href="/api/health"><Activity aria-hidden="true" />查看本平台服务健康状态</a>
            </div>
            <details className="deployment-help-template">
              <summary>
                <span>中文助理交付偏好模板</span>
                <ChevronDown aria-hidden="true" className="deployment-help-chevron" />
              </summary>
              <label>复制到“助理设置 → 工作要求”
                <textarea ref={preferenceField} readOnly value={preference} rows={4} />
              </label>
              <button type="button" onClick={() => void copyPreference()}><Copy aria-hidden="true" />复制模板</button>
              <p role="status">{copyStatus}</p>
            </details>
          </div>
        </div>
      </details>
    </section>
  );
}
