import catalog from './zh-CN.json';

const words: Record<string, string> = catalog;
const MESSAGES: Record<string, string> = {
  'Use a filename without directory paths, device names or control characters': '文件名不能包含路径、设备保留名或控制字符，且长度不能超过 180 个字符。',
  'File exceeds 100000000 bytes': '单个附件不能超过 100 MB。',
  'Add files to an active or paused task, or create a follow-up task': '仅可向尚未结束的任务添加附件；已结束的任务请创建后续任务。',
  'Connect a model first (Setup → Model)': '没有已启用的模型连接。若已保存，请在“系统设置 → 模型”中启用后再试。',
  'Create a tool authorization first (Setup → Authorization)': '请先在“系统设置 → 工具授权”中创建有效授权。',
  'Authorization grant is revoked or expired': '任务使用的授权已撤销或过期，请检查工具授权。',
  'The selected model provider is disabled': '任务指定的模型连接已停用，请在模型设置中启用。',
  'Configure a model provider before executing this task': '执行任务前，请先配置并启用模型连接。',
  'Model providers are temporarily rate limited': '模型服务暂时限流，正在等待恢复。',
  'Estimated model cost budget cannot be verified or would be exceeded.': '模型单价、币种或预估费用不符合当前设置，请检查“选模与费用”。',
  'Model provider changed before dispatch': '模型连接已更新，将按最新配置重新选择。',
  'Model routing policy changed before dispatch': '选模策略已更新，将按最新策略重新选择。',
  'Only team administrators can change the colony': '仅团队管理员可以调整蜂群。',
  'Only whole objectives can be cancelled from the console': '控制台仅支持取消完整目标。',
  'Objective text is too short': '目标描述过短，请至少输入 3 个字符。',
  'Your session ended; sign in again': '登录已失效，请重新登录。',
  'Invalid authentication token': '登录凭据无效，请重新登录。',
  'Invalid email or password': '邮箱或密码不正确。',
  'A valid email is required': '请输入有效的邮箱地址。',
  'Password must contain 10–1024 characters': '密码长度须为 10 至 1024 个字符。',
  'A name of 1–200 characters is required': '姓名长度须为 1 至 200 个字符。',
  'A team name of 1–200 characters is required': '团队名称长度须为 1 至 200 个字符。',
  'An account with this email already exists': '该邮箱已注册。',
  'Invitation is invalid, expired or already used': '邀请码无效、已过期或已被使用。',
  'Artifact evidence must already be verified': '成果引用的证据尚未通过验证。',
  'Runtime liveness': '运行节点心跳',
  'Unknown command': '未知命令',
  'Untitled': '未命名任务',
  'Reading the brief': '正在阅读任务说明',
  'Last task failed': '上一项任务执行失败',
  'Paused by operator': '用户已暂停',
  'Resumed by operator': '用户已恢复',
  'Retired by operator': '用户已退役',
  'Cancelled by operator': '用户已取消',
  'Planning objective': '正在规划目标',
  'Context returned': '已返回所需上下文',
  'Consensus round opened': '已发起共识评审',
  'Evidence for a key claim is thin': '关键结论缺乏充分证据',
  'Unknown agent': '工蜂不存在',
  'Unknown task': '任务不存在',
  'The orchestrator cannot be paused': '协调蜂不支持暂停操作',
  'The orchestrator cannot be retired': '协调蜂不支持退役操作',
  'Only one orchestrator is supported': '模拟器仅支持一只协调蜂',
  'Agent is not paused': '该工蜂当前未暂停',
  'Task is already completing': '任务正在完成交付',
  'Objective rejected': '目标未通过评审',
  'Rejected twice by review': '成果连续两次未通过评审',
  'Liveness pulse': '存活心跳',
  local: '本地',
  operator: '用户操作',
  retired: '已退役',
};

/** Only known system text is localized. User titles, model IDs and unknown errors stay intact. */
export function systemText(text: string): string {
  if (Object.hasOwn(MESSAGES, text)) return MESSAGES[text];
  if (Object.hasOwn(words, text)) return words[text];
  const prefix = /^(Fault: |Help requested: |Blocked: |Accept result: )(.*)$/s.exec(text);
  if (prefix) return ({ 'Fault: ': '执行异常：', 'Help requested: ': '请求协助：', 'Blocked: ': '任务受阻：', 'Accept result: ': '评审成果：' }[prefix[1]] ?? '') + systemText(prefix[2]);
  const node = /^(\d+) runtime nodes?$/.exec(text);
  if (node) return `${node[1]} 个运行节点`;
  const review = /^Reviewing a candidate \(([^)]+) lens\)$/.exec(text);
  if (review) return `正在审查候选成果（${({ evidence: '证据', correctness: '正确性', completeness: '完整性', safety: '安全性', feasibility: '可行性' } as Record<string,string>)[review[1]] ?? review[1]}角度）`;
  const operator = /^Operator (pause|resume|cancel) on a task$/.exec(text);
  if (operator) return `用户${({ pause: '暂停', resume: '恢复', cancel: '取消' } as Record<string,string>)[operator[1]]}了任务`;
  return text;
}

const DEFAULT_NAMES: Record<string, string> = {
  Orchestrator: '协调蜂', Scout: '侦察蜂', Forager: '采集蜂', Builder: '构建蜂', Guard: '验证蜂', Keeper: '记忆蜂',
};

/** Generated default names are translated; custom names remain the user's text. */
export function agentName(name: string): string {
  const match = /^(Orchestrator|Scout|Forager|Builder|Guard|Keeper)(?: (\d{2,}))?$/.exec(name);
  return match ? DEFAULT_NAMES[match[1]] + (match[2] ? ` ${match[2]}` : '') : name;
}

export const GROUP_LABEL = { Look: '外观', Motion: '运动', Traffic: '通信', Field: '活动痕迹', System: '系统' };
export const MODE_LABEL: Record<string, string> = { live: '实时', simulated: '模拟', replay: '回放' };
export const TASK_LABEL: Record<string, string> = { queued: '排队中', assigned: '已分配', running: '执行中', done: '已完成', failed: '失败', cancelled: '已取消' };
export const VOTE_LABEL: Record<string, string> = { approve: '赞成', reject: '反对', abstain: '弃权', approved: '已通过', rejected: '未通过', 'no-quorum': '未达到最低支持数' };

export function providerState(enabled: boolean) {
  return enabled ? { status: '已启用', action: '停用此连接' } : { status: '已停用', action: '启用此连接' };
}
