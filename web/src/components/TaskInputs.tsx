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
          Attach files
          <small>Select multiple files. Execution starts once all uploads finish.</small>
        </span>
        <input
          type="file"
          multiple
          aria-label="Task attachments"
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
                aria-label={`Remove file ${file.name}`}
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
        <summary>Reference materials (optional)</summary>
        <label className="checkbox-field">
          <input
            type="checkbox"
            checked={selected === null}
            onChange={(event) => setSelected(event.target.checked ? null : [])}
          />
          Search available knowledge as needed
        </label>
        <p className="field-hint">
          Team tasks only search shared material. Turn off automatic retrieval to use only selected sources.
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
                <small>{source.scope === "team" ? "Team" : "Private"}</small>
              </label>
            ))}
        {!sources.length && (
          <p className="field-hint">
            No sources yet. Import a file under Knowledge.
          </p>
        )}
      </details>
    </div>
  );
}
