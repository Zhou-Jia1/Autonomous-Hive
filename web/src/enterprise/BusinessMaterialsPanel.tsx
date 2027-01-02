import { useCallback, useEffect, useRef, useState } from "react";
import { Download, FileUp, Paperclip, RefreshCw } from "lucide-react";
import { enterprise, dateLabel, RequestError } from "./api";
import type { BusinessRecord, User } from "./api";
import {
  fileSha256,
  revenueResponse,
  uploadBusinessMaterial,
} from "./revenue-api";
import {
  fullReadable,
  materialUploadReason,
  materialMatchesCommand,
  restoreMaterialCommand,
  revenueStorageKey,
} from "./revenue-model";
import type { BusinessMaterial, MaterialCommand } from "./revenue-model";
import "./revenue.css";

export function BusinessMaterialsPanel(props: {
  record: BusinessRecord;
  user: User;
  onRecordChanged: (record: BusinessRecord) => void;
  onMutationBlocked?: (recordId: string, blocked: boolean) => void;
}) {
  if (!fullReadable(props.record))
    return (
      <section className="ent-panel">
        <h2>业务材料</h2>
        <p className="ent-note">读取材料需要完整业务数据权限。</p>
      </section>
    );
  return <MaterialControls key={props.record.id} {...props} />;
}

function MaterialControls({
  record,
  user,
  onRecordChanged,
  onMutationBlocked,
}: {
  record: BusinessRecord;
  user: User;
  onRecordChanged: (record: BusinessRecord) => void;
  onMutationBlocked?: (recordId: string, blocked: boolean) => void;
}) {
  const [materials, setMaterials] = useState<BusinessMaterial[]>([]);
  const [file, setFile] = useState<File | null>(null);
  const storageKey = revenueStorageKey(user, record.id, "material");
  const [pending, setPending] = useState<MaterialCommand | null>(() => {
    try {
      return restoreMaterialCommand(
        sessionStorage.getItem(storageKey),
        record.id,
      );
    } catch {
      return null;
    }
  });
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [rejected, setRejected] = useState(false);
  const busyRef = useRef(false);
  const mounted = useRef(true);
  const sequence = useRef(0);
  const changeRef = useRef(onRecordChanged);
  changeRef.current = onRecordChanged;
  const blockRef = useRef(onMutationBlocked); blockRef.current = onMutationBlocked;
  useEffect(() => { blockRef.current?.(record.id, busy || !!pending); }, [record.id, busy, !!pending]);
  useEffect(() => () => blockRef.current?.(record.id, false), [record.id]);
  const uploadReason = materialUploadReason(record, user);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
      sequence.current++;
    };
  }, []);
  const load = useCallback(async () => {
    const request = ++sequence.current;
    setLoading(true);
    try {
      const items = await enterprise<BusinessMaterial[]>(
        `/records/${encodeURIComponent(record.id)}/materials`,
      );
      if (request === sequence.current) setMaterials(items);
    } catch (cause) {
      if (request === sequence.current) setError((cause as Error).message);
    } finally {
      if (request === sequence.current) setLoading(false);
    }
  }, [record.id]);
  useEffect(() => {
    void load();
  }, [load, record.version]);
  function save(command: MaterialCommand | null) {
    if (command) sessionStorage.setItem(storageKey, JSON.stringify(command));
    else sessionStorage.removeItem(storageKey);
    setPending(command);
  }
  async function status(command: MaterialCommand) {
    const query = new URLSearchParams({
      record_id: record.id,
      idempotency_key: command.idempotency_key,
    });
    const result = await enterprise<{
      found: boolean;
      material: BusinessMaterial | null;
      record_version: number;
    }>(`/material-upload-status?${query}`);
    if (result.found) {
      if (!materialMatchesCommand(result.material, command))
        throw new Error(
          "服务端保存的文件身份与原上传命令不一致，请核查名称、字节数及 SHA-256；原请求已保留。",
        );
      save(null);
      setFile(null);
      setRejected(false);
      setNotice("已核对原上传，材料已保存；不会重复新增文件。");
      const next = await enterprise<BusinessRecord>(
        `/records/${encodeURIComponent(record.id)}`,
      );
      if (mounted.current) changeRef.current(next);
      await load();
    }
    return result.found;
  }
  async function check() {
    if (busyRef.current || !pending) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      if (!(await status(pending)))
        setNotice(
          "尚未找到原上传结果。请重新选择原文件，核对摘要后使用原版本及原标识重试。",
        );
    } catch (cause) {
      setError(`原上传结果仍未知：${(cause as Error).message}。请保留此请求。`);
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  async function upload() {
    if (busyRef.current || !file || (!pending && uploadReason)) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    setRejected(false);
    let sent = false;
    let activeCommand = pending;
    try {
      if (pending && (await status(pending))) return;
      const sha256 = await fileSha256(file);
      if (
        pending &&
        (pending.name !== file.name ||
          pending.bytes !== file.size ||
          pending.sha256 !== sha256)
      )
        throw new Error(
          "请选择原文件：名称、大小及 SHA-256 必须与原上传完全相同。",
        );
      const command: MaterialCommand = pending || {
        record_id: record.id,
        version: record.version,
        idempotency_key: crypto.randomUUID(),
        name: file.name,
        bytes: file.size,
        sha256,
      };
      activeCommand = command;
      try {
        save(command);
      } catch {
        throw new Error(
          "浏览器无法保存上传命令，本次尚未提交，请允许会话存储后重试。",
        );
      }
      sent = true;
      const result = await uploadBusinessMaterial(command, file);
      if (!mounted.current) return;
      if (!materialMatchesCommand(result.material, command))
        throw new Error(
          "服务端返回的材料与所选文件不一致，请保留原请求并核查文件身份。",
        );
      save(null);
      setFile(null);
      changeRef.current(result.record);
      setNotice(
        result.replayed
          ? "已核对原上传结果。"
          : "文件已保存为不可变材料；业务记录版本已更新。",
      );
      await load();
    } catch (cause) {
      if (!mounted.current) return;
      if (
        sent &&
        cause instanceof RequestError &&
        [409, 422].includes(cause.status) &&
        activeCommand
      ) {
        try {
          const query = new URLSearchParams({
            record_id: record.id,
            idempotency_key: activeCommand.idempotency_key,
          });
          const outcome = await enterprise<{ found: boolean }>(
            `/material-upload-status?${query}`,
          );
          setRejected(outcome.found === false);
        } catch {
          /* A changed permission cannot prove the original upload was rejected. */
        }
      }
      setError(
        `${sent ? "上传尚需核对：" : ""}${(cause as Error).message}${sent ? "。原命令和文件摘要已保留。" : ""}`,
      );
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  async function download(material: BusinessMaterial) {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(true);
    setError("");
    try {
      const response = await fetch(
        `/api/enterprise/materials/${encodeURIComponent(material.id)}/download`,
        { credentials: "same-origin" },
      );
      if (!response.ok) await revenueResponse(response);
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = material.name;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) {
      if (mounted.current) setError(`下载未完成：${(cause as Error).message}`);
    } finally {
      busyRef.current = false;
      if (mounted.current) setBusy(false);
    }
  }
  return (
    <section className="ent-panel revenue-panel" aria-label="业务材料">
      <div className="ent-panel-title">
        <div>
          <h2>
            <Paperclip size={18} />
            业务材料
          </h2>
          <p className="ent-muted">
            固定实际文件、摘要与上传时的业务版本。材料不可覆盖；上传文件不等于交付已验收。
          </p>
        </div>
        <button
          className="ent-button"
          disabled={loading || busy}
          onClick={() => void load()}
        >
          <RefreshCw size={14} />
          刷新材料
        </button>
      </div>
      {error && (
        <p className="ent-error" role="alert">
          {error}
        </p>
      )}
      {notice && (
        <p className="revenue-success" role="status">
          {notice}
        </p>
      )}
      {pending && (
        <div className="ent-warning" role="status">
          <strong>原上传等待核对</strong>
          <p>
            {pending.name} · 原记录版本 {pending.version}
          </p>
          <code>{pending.idempotency_key}</code>
          <p>
            刷新后文件不会自动恢复。先核对原结果；如仍未找到，重新选择同一文件并复用原命令。
          </p>
          <button
            className="ent-button"
            disabled={busy}
            onClick={() => void check()}
          >
            核对原上传结果
          </button>
          {rejected && (
            <button
              className="ent-button"
              disabled={busy}
              onClick={() => {
                save(null);
                setRejected(false);
                setNotice(
                  "已清除被服务端拒绝的请求，可按当前版本重新选择文件上传。",
                );
              }}
            >
              清除已拒绝的请求
            </button>
          )}
        </div>
      )}
      {loading ? (
        <p className="ent-muted">正在读取材料…</p>
      ) : materials.length ? (
        <ul className="revenue-materials">
          {materials.map((material) => (
            <li key={material.id}>
              <div>
                <strong>{material.name}</strong>
                <p>
                  {material.bytes.toLocaleString("zh-CN")} 字节 ·{" "}
                  {dateLabel(material.created_at)}
                </p>
                <code>SHA-256 {material.sha256}</code>
              </div>
              <button
                type="button"
                className="ent-button"
                disabled={busy}
                onClick={() => void download(material)}
              >
                <Download size={14} />
                下载
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <p className="ent-muted">尚无实际上传的业务材料。</p>
      )}
      {(!uploadReason || pending) && (
        <div className="revenue-upload">
          <label>
            选择{pending ? "原" : "业务"}文件
            <input
              type="file"
              disabled={busy}
              onClick={(event) => {
                event.currentTarget.value = "";
                setFile(null);
              }}
              onChange={(event) => setFile(event.target.files?.[0] || null)}
            />
          </label>
          <button
            type="button"
            className="ent-button"
            disabled={busy || !file || (!!uploadReason && !pending)}
            onClick={() => void upload()}
          >
            <FileUp size={15} />
            {busy
              ? "正在核对…"
              : pending
                ? "使用原文件与原命令重试"
                : "上传并固定文件"}
          </button>
        </div>
      )}
      {uploadReason && <p className="ent-note">{uploadReason}</p>}
    </section>
  );
}
