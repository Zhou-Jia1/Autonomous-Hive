export type FieldDefinition = {
  name: string;
  label: string;
  type?: string;
  initial?: string;
  required?: boolean;
  hint?: string;
  min?: number;
  max?: number;
};

export const resourceFields: Record<string, FieldDefinition[]> = {
  goals: [
    { name: "name", label: "目标名称", required: true },
    { name: "objective", label: "长期目标", type: "textarea", required: true },
    {
      name: "interval_seconds",
      label: "检查间隔（秒）",
      type: "number",
      initial: "3600",
      min: 60,
      hint: "至少 60 秒；仅由事件触发时可留空。",
    },
    { name: "event_type", label: "事件触发名称（可选）" },
    { name: "provider_id", label: "模型", type: "provider", required: true },
    { name: "grant_id", label: "授权", type: "grant", required: true },
    {
      name: "token_budget",
      label: "每次任务 Token 预算",
      type: "number",
      min: 100,
      hint: "留空表示不限额。",
    },
    { name: "scope", label: "可见范围", type: "scope" },
  ],
  workflows: [
    { name: "name", label: "流程名称", required: true },
    { name: "description", label: "适用条件" },
    {
      name: "steps",
      label: "步骤 JSON",
      type: "json",
      initial:
        '[\n  {"id":"investigate","goal":"根据任务目标收集证据","depends_on":[],"mode":"hive"},\n  {"id":"deliver","goal":"整理验证后的结果","depends_on":["investigate"],"mode":"hybrid"}\n]',
      required: true,
      hint: "每个步骤需要唯一 id、goal 和 depends_on，依赖不能形成循环。",
    },
    { name: "scope", label: "可见范围", type: "scope" },
  ],
  grants: [
    { name: "name", label: "授权名称", required: true },
    {
      name: "tools",
      label: "允许执行的工具",
      initial:
        "files.read,files.write,files.list,json.query,artifacts.read,web.search,web.read",
      required: true,
    },
    {
      name: "domains",
      label: "授权 HTTP 域名（逗号分隔）",
      hint: "安全项目、HTTP 接口调用和下载使用这份授权的域名范围。*.example.com 只匹配子域，根域 example.com 单独列出。公开网页搜索与阅读使用独立的公网访问策略。",
    },
    {
      name: "credential_ids",
      label: "允许使用的服务凭据 ID（逗号分隔）",
      hint: "在服务凭据页复制 ID。留空表示不允许使用凭据；* 表示允许使用自己的全部凭据。",
    },
    {
      name: "daily_tokens",
      label: "每日 Token 预算",
      type: "number",
      min: 100,
      hint: "留空表示每日 Token 不限额，仍记录实际消耗。",
    },
    { name: "expires_at", label: "到期时间（可选）", type: "datetime-local" },
    {
      name: "tool_timeout_seconds",
      label: "单次工具执行超时（秒）",
      type: "number",
      initial: "120",
      min: 1,
      max: 86400,
      required: true,
    },
    {
      name: "max_download_bytes",
      label: "单次下载字节上限",
      type: "number",
      initial: "100000000",
      min: 1024,
      max: 100000000000,
      required: true,
    },
    {
      name: "allow_private_network",
      label: "允许访问内网地址",
      type: "checkbox",
      hint: "仅在任务需要访问已授权的内网服务时开启。",
    },
  ],
  settings: [
    { name: "name", label: "连接名称", required: true },
    {
      name: "base_url",
      label: "API 地址",
      initial: "https://api.openai.com/v1",
      type: "url",
      required: true,
    },
    { name: "model", label: "模型标识", required: true },
    { name: "api_key", label: "API Key", type: "password" },
    {
      name: "output_token_parameter",
      label: "输出 Token 参数",
      initial: "max_tokens",
      required: true,
      hint: "按服务协议填写 max_tokens 或 max_completion_tokens。",
    },
    {
      name: "priority",
      label: "自动选择优先级",
      type: "number",
      initial: "0",
      min: -10,
      max: 10,
      required: true,
    },
    { name: "enabled", label: "启用此连接", type: "checkbox", initial: "true" },
    {
      name: "max_output_tokens",
      label: "单次输出 Token 上限",
      type: "number",
      initial: "4096",
      min: 256,
      max: 65536,
      required: true,
    },
    {
      name: "timeout_seconds",
      label: "请求超时（秒）",
      type: "number",
      initial: "120",
      min: 5,
      max: 600,
      required: true,
    },
  ],
  credentials: [
    { name: "name", label: "凭据名称", required: true },
    {
      name: "headers",
      label: "HTTP 请求头 JSON",
      type: "json",
      initial: "{}",
      required: true,
      hint: "填写由请求头名称和字符串值组成的 JSON 对象。保存后内容加密，无法从列表中读取。",
    },
  ],
  capabilities: [
    {
      name: "name",
      label: "能力标识",
      initial: "custom.lookup",
      required: true,
    },
    {
      name: "description",
      label: "能力说明",
      type: "textarea",
      required: true,
    },
    { name: "kind", label: "执行方式", type: "kind" },
    {
      name: "input_schema",
      label: "输入 JSON Schema",
      type: "json",
      initial: '{"type":"object"}',
      required: true,
    },
    {
      name: "output_schema",
      label: "输出 JSON Schema",
      type: "json",
      initial: '{"type":"object"}',
      required: true,
    },
    {
      name: "configuration",
      label: "执行配置 JSON",
      type: "json",
      initial: '{"url":"https://example.com/api","method":"POST"}',
      required: true,
      hint: "HTTP 需设置 url、method；Python 需设置 code。敏感请求头请使用服务凭据。",
    },
    {
      name: "credential_id",
      label: "HTTP 服务凭据（可选）",
      type: "credential",
      hint: "选择后会写入 configuration.credential_id；执行任务的授权还需允许使用该凭据 ID。",
    },
    {
      name: "test_cases",
      label: "验证用例 JSON",
      type: "json",
      initial: "[]",
      required: true,
      hint: "每项包含 input 和 expected；至少添加一项后才能运行验证。",
    },
    { name: "scope", label: "可见范围", type: "scope" },
  ],
};
