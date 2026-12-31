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
  "web.search": "Web search",
  "web.read": "Web page reader",
  "image.ocr": "Image text recognition (OCR)",
  "files.read": "Read task files",
  "files.write": "Write task files",
  "files.list": "List task files",
  "artifacts.read": "Read evidence receipts",
  "evidence.search": "Search existing evidence",
  "json.query": "Query JSON",
  "http.request": "Call HTTP APIs",
  "http.download": "Download file",
  "python.run": "Isolated Python",
  "process.run": "Isolated commands",
  "capabilities.propose": "Propose tools",
  "capabilities.evaluate": "Verify and enable capabilities",
  "capabilities.search": "Discover and attach capabilities",
  "materials.list": "View task attachments",
  "materials.copy": "Copy task attachments",
  "knowledge.search": "Search knowledge",
  "knowledge.read": "Read cited material",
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
      <strong>Effective tools</strong>
      <p>
        Web search: {allowed("web.search") ? "Allowed" : "Not granted"} · Web reading: {allowed("web.read") ? "Allowed" : "Not granted"}
      </p>
      <div className="tool-chips">
        {tools.map((name) => (
          <span key={name}>
            {name === "*" ? "All tools" : labels[name] || name}
          </span>
        ))}
      </div>
      {!allowed("web.search") && (
        <p className="field-hint">
          This grant cannot search current sources. Enable Web research under Grants for time-sensitive tasks.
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
      <legend>Allowed tools</legend>
      <input type="hidden" name="tools" value={selected.join(",")} />
      <div className="tool-presets">
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected(RESEARCH_TOOLS)}
        >
          Web research
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected(LOCAL_TOOLS)}
        >
          Local files only
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected([...RESEARCH_TOOLS, ...DATA_TOOLS])}
        >
          Data analysis
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected([...RESEARCH_TOOLS, ...DOCUMENT_TOOLS])}
        >
          Documents
        </button>
        <button
          type="button"
          className="secondary"
          onClick={() => setSelected(["*"])}
        >
          All tools
        </button>
      </div>
      <p className="field-hint">
        The name identifies the grant. The tool selections below determine access. Web search and public page reading require no separate search key.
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
                    ? definition.description || "MCP tools"
                    : name}
                </small>
              </span>
            </label>
          );
        })}
      </div>
      {selected.includes("*") && (
        <p className="field-hint">
          All tools includes code execution and HTTP writes. Domain and credential restrictions still apply. Isolated execution requires Docker.
        </p>
      )}
      {error && (
        <p role="alert" className="error">
          Could not load tools: {error}
        </p>
      )}
    </fieldset>
  );
}
