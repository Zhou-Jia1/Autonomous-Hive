import { FilePlus2, X } from "lucide-react";
import type { Entity } from "../api";

export function TaskInputs({
  files,
  setFiles,
  sources,
  selected,
  setSelected,
}: {
  files: File[];
  setFiles: (value: File[]) => void;
  sources: Entity[];
  selected: string[] | null;
  setSelected: (value: string[] | null) => void;
}) {
  return (
    <div className="task-inputs">
      <label className="file-drop">
        <FilePlus2 size={20} />
        <span>
          添加任务附件
          <small>可一次选择多个文件；资料上传完成后才开始执行。</small>
        </span>
        <input
          type="file"
          multiple
          aria-label="任务附件"
          onChange={(event) => {
            setFiles([...files, ...Array.from(event.target.files || [])]);
            event.target.value = "";
          }}
        />
      </label>
      {!!files.length && (
        <div className="selected-files">
          {files.map((file, index) => (
            <div key={`${file.name}:${index}`}>
              <span>
                {file.name}
                <small>{(file.size / 1024).toFixed(1)} KB</small>
              </span>
              <button
                type="button"
                className="icon-button"
                aria-label={`移除附件 ${file.name}`}
                onClick={() =>
                  setFiles(files.filter((_, position) => position !== index))
                }
              >
                <X size={14} />
              </button>
            </div>
          ))}
        </div>
      )}
      <details className="knowledge-selection">
        <summary>引用知识资料（可选）</summary>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={selected === null}
            onChange={(event) => setSelected(event.target.checked ? null : [])}
          />
          按需检索当前可见的知识库
        </label>
        <p className="field-hint">
          团队共享任务只检索已共享的知识；也可取消自动检索，只选择指定来源。
        </p>
        {selected !== null &&
          sources
            .filter((source) => source.status === "ready")
            .map((source) => (
              <label className="checkbox-field" key={source.id}>
                <input
                  type="checkbox"
                  checked={selected.includes(source.id)}
                  onChange={(event) =>
                    setSelected(
                      event.target.checked
                        ? [...selected, source.id]
                        : selected.filter((id) => id !== source.id),
                    )
                  }
                />
                {source.name}
                <small>{source.scope === "team" ? "团队共享" : "私有"}</small>
              </label>
            ))}
        {!sources.length && (
          <p className="field-hint">
            知识库尚无资料，可先在左侧“知识资料”中导入。
          </p>
        )}
      </details>
    </div>
  );
}
