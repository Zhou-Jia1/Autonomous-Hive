import { useEffect, useState } from "react";
import { api } from "../api";
import type { Entity } from "../api";

export const LOCAL_TOOLS = [
  "files.read",
  "files.write",
  "files.list",
  "artifacts.read",
  "evidence.search",
  "json.query",
  "capabilities.search",
  "materials.list",
  "materials.copy",
];
export const RESEARCH_TOOLS = [
  ...LOCAL_TOOLS,
  "web.search",
  "web.read",
  "image.ocr",
  "knowledge.search",
  "knowledge.read",
];
const labels: Record<string, string> = {
  "web.search": "联网搜索",
  "web.read": "网页正文阅读",
  "image.ocr": "图片文字识别 OCR",
  "files.read": "读取任务文件",
  "files.write": "写入任务文件",
  "files.list": "列出任务文件",
  "artifacts.read": "读取证据回执",
  "evidence.search": "检索已有证据",
  "json.query": "JSON 查询",
  "http.request": "HTTP 接口调用",
  "http.download": "下载文件",
  "python.run": "隔离 Python",
  "process.run": "隔离命令执行",
  "capabilities.propose": "提议新工具",
  "capabilities.evaluate": "验证并启用新能力",
  "capabilities.search": "发现并挂载能力",
  "materials.list": "查看任务附件",
  "materials.copy": "复制任务附件",
  "knowledge.search": "检索知识资料",
  "knowledge.read": "读取知识引用",
};
const DATA_TOOLS = [
  "table.read",
  "table.write",
  "table.query",
  "database.query",
  "hash.compute",
];
const DOCUMENT_TOOLS = [
  "document.read",
  "document.create",
  "table.read",
  "table.write",
  "archive.pack",
  "archive.unpack",
  "hash.compute",
];

export function ToolAccessSummary({ tools }: { tools: string[] }) {
  const allowed = (name: string) => tools.includes("*") || tools.includes(name);
  return (
    <div className="tool-access-summary">
      <strong>生效的工具能力</strong>
      <p>
        网页搜索：{allowed("web.search") ? "已开放" : "未授权"} · 网页阅读：
        {allowed("web.read") ? "已开放" : "未授权"}
      </p>
      <div className="tool-chips">
        {tools.map((name) => (
          <span key={name}>
            {name === "*" ? "全部工具" : labels[name] || name}
          </span>
        ))}
      </div>
      {!allowed("web.search") && (
        <p className="field-hint">
          此授权无法搜索最新资料。需要时效性调查时，请在长期授权中选择“联网研究”。
        </p>
      )}
    </div>
  );
}

export function GrantToolPicker({ initial }: { initial: string[] }) {
  const [selected, setSelected] = useState(initial);
  const [catalogue, setCatalogue] = useState<Entity[]>([]);
  const [error, setError] = useState("");
  useEffect(() => {
    let live = true;
    api("/capabilities")
      .then((result) => {
        if (live)
          setCatalogue([
            ...result.builtin,
            ...(result.mcp || []),
            ...result.custom.filter((item: Entity) => item.status === "active"),
          ]);
      })
      .catch((error) => {
        if (live) setError(error.message);
      });
    return () => {
      live = false;
    };
  }, []);
  const names = Array.from(
    new Set([
      ...catalogue.map((item) => item.name),
      ...selected.filter((name) => name !== "*"),
    ]),
  );
  const definitions = new Map(catalogue.map((item) => [item.name, item]));
  function toggle(name: string, checked: boolean) {
    const current = selected.includes("*") ? names : selected;
    setSelected(
      checked
        ? Array.from(new Set([...current, name]))
        : current.filter((value) => value !== name),
    );
  }
  return (
    <fieldset className="grant-tool-picker">
      <legend>允许执行的工具</legend>
      <input type="hidden" name="tools" value={selected.join(",")} />
      <div className="tool-presets">
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected(RESEARCH_TOOLS)}
        >
          联网研究
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected(LOCAL_TOOLS)}
        >
          仅本地文件
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected([...RESEARCH_TOOLS, ...DATA_TOOLS])}
        >
          数据分析
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected([...RESEARCH_TOOLS, ...DOCUMENT_TOOLS])}
        >
          文档生产
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected(["*"])}
        >
          全部工具
        </button>
      </div>
      <p className="field-hint">
        授权名称只用于识别，实际权限由下面的工具选项决定。联网搜索与公开网页阅读无需另配搜索密钥。
      </p>
      <div className="grant-tool-options">
        {names.map((name) => {
          const definition = definitions.get(name);
          return (
            <label className="checkbox-field" key={name}>
              <input
                type="checkbox"
                checked={selected.includes("*") || selected.includes(name)}
                onChange={(event) => toggle(name, event.target.checked)}
              />
              <span>
                {definition?.mcp_server_name
                  ? `${definition.mcp_server_name} / ${definition.mcp_tool_name}`
                  : labels[name] || definition?.title || name}
                <small>
                  {definition?.mcp_server_name
                    ? definition.description || "MCP 工具"
                    : name}
                </small>
              </span>
            </label>
          );
        })}
      </div>
      {selected.includes("*") && (
        <p className="field-hint">
          全部工具包括代码执行与 HTTP 写入能力；HTTP
          仍受域名与凭据范围限制，隔离执行需要 Docker 环境。
        </p>
      )}
      {error && (
        <p role="alert" className="error">
          工具目录加载失败：{error}
        </p>
      )}
    </fieldset>
  );
}
