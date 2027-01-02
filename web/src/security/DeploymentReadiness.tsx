import { useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { ArrowLeft, ArrowRight, Cpu, FileKey2, Plus, Save } from "lucide-react";
import { Notice, Panel } from "./components";
import DeploymentHelp from "./DeploymentHelp";
import { DeploymentFormFields } from "./DeploymentFormFields";
import { DeploymentHistory } from "./DeploymentHistory";
import { detectWindowsPackageArchitecture } from "./deployment-package";
import {
  changeServerProfile, changeServiceInstance, deploymentSteps, fieldsForDeployment, hashLocalMedia, instanceObservation,
  observationBody, replaceInstallationMedia,
} from "./deployment-readiness-model";
import type { Observations } from "./deployment-readiness-model";
import { items, stamp } from "./model";
import type { Row } from "./model";
import "./deployment-readiness.css";

type Props = {
  data: Row;
  busy: boolean;
  observe: (signal: AbortSignal) => Promise<Row>;
  readPage: (offset: number, signal: AbortSignal) => Promise<Row>;
  save: (observations: Observations) => Promise<void>;
  onFailure: (error: unknown) => void;
};

export function DeploymentReadiness({ data, busy, observe, readPage, save, onFailure }: Props) {
  const fields = fieldsForDeployment(data.catalogue);
  const [history, setHistory] = useState(() => items(data));
  const [nextOffset, setNextOffset] = useState<number | null>(() => Number.isSafeInteger(data.next_offset) ? data.next_offset : null);
  const [step, setStep] = useState(0);
  const [draft, setDraft] = useState<Observations>({});
  const [revisionFrom, setRevisionFrom] = useState("");
  const [fault, setFault] = useState("");
  const [feedback, setFeedback] = useState("");
  const [working, setWorking] = useState(false);
  const [mediaInfo, setMediaInfo] = useState<Awaited<ReturnType<typeof detectWindowsPackageArchitecture>> | null>(null);
  const knownMedia = useRef(false);
  const operation = useRef<AbortController | null>(null);
  const form = useRef<HTMLFormElement | null>(null);
  const stepHeading = useRef<HTMLHeadingElement | null>(null);
  const pendingSave = useRef(false);
  useEffect(() => () => operation.current?.abort(), []);
  const locked = busy || working;
  const current = deploymentSteps[step];
  const nativeProfile = draft.server_profile === "native_hive";
  const changed = Object.values(draft).some(value => value && value !== "unknown");
  function goToStep(index: number) {
    if (!form.current?.reportValidity()) return;
    setStep(index);
    requestAnimationFrame(() => stepHeading.current?.focus());
  }
  const update = (key: string, value: string) => {
    if (key === "server_profile") {
      setDraft(previous => changeServerProfile(previous, value, fields?.get(key)?.default));
      setFault(""); setFeedback("已切换验收对象，请重新记录该服务的环境、授权及重启前后观测。");
      return;
    }
    if (key === "actual_sha256" || (["package_kind", "package_arch"].includes(key)
        && draft[key] && draft[key] !== "unknown" && draft[key] !== value)) {
      const established = knownMedia.current || key !== "actual_sha256";
      knownMedia.current = false; setMediaInfo(null);
      setDraft(previous => replaceInstallationMedia(previous, { [key]: value }, established));
      setFault(""); setFeedback("请按当前介质重新核对包型、架构、安装、授权与重启验收。");
      return;
    }
    if (key === "instance_before" || key === "instance_after") {
      setDraft(previous => changeServiceInstance(previous, key === "instance_before" ? "before" : "after", value));
      setFault(""); setFeedback(""); return;
    }
    setDraft(previous => ({ ...previous, [key]: value }));
    setFault(""); setFeedback("");
  };

  function start(record?: Row) {
    if (locked || !fields) return;
    try {
      const values = record ? observationBody(fields, record.observations || {}) : {};
      setDraft(values); setRevisionFrom(record?.id || ""); setStep(0);
      knownMedia.current = !!record && Object.entries(values).some(([key, value]) =>
        !["client_arch", "server_profile", "expected_sha256"].includes(key) && value && value !== "unknown");
      setMediaInfo(null);
      setFault(""); setFeedback(record ? "已载入历史观测。保存后会新增一条记录。" : "");
      requestAnimationFrame(() => stepHeading.current?.focus());
    } catch (error) { setFault((error as Error).message); }
  }

  async function sample(phase: "before" | "after") {
    if (!nativeProfile || locked) return;
    const controller = new AbortController();
    operation.current?.abort(); operation.current = controller;
    setWorking(true); setFault(""); setFeedback("");
    try {
      const response = await observe(controller.signal);
      if (controller.signal.aborted) return;
      const values = instanceObservation(phase, response);
      setDraft(previous => ({ ...changeServiceInstance(previous, phase, values[`instance_${phase}`]), server_os: values.server_os }));
      setFeedback(`已于 ${stamp(response.observed_at)} 采集本平台响应进程的操作系统和实例标识。`);
    } catch (error) {
      if (!controller.signal.aborted) { setFault((error as Error).message); onFailure(error); }
    } finally { if (!controller.signal.aborted) setWorking(false); }
  }

  async function digest(file?: File) {
    if (!file) return;
    const controller = new AbortController();
    operation.current?.abort(); operation.current = controller;
    setWorking(true); setFault(""); setFeedback(""); setMediaInfo(null);
    const previousMedia = knownMedia.current;
    try {
      const [hash, architecture] = await Promise.allSettled([hashLocalMedia(file), detectWindowsPackageArchitecture(file)]);
      if (controller.signal.aborted) return;
      if (architecture.status === "fulfilled") setMediaInfo(architecture.value);
      knownMedia.current = hash.status === "fulfilled";
      if (hash.status === "fulfilled") {
        setDraft(previous => replaceInstallationMedia(previous, { actual_sha256: hash.value }, previousMedia));
        setFeedback("已在浏览器计算并填入本地文件 SHA-256。");
      } else {
        setDraft(previous => replaceInstallationMedia(previous, {}, previousMedia));
        setFault(hash.reason instanceof Error ? hash.reason.message : "本地文件摘要读取失败。");
      }
    } catch (error) { if (!controller.signal.aborted) setFault((error as Error).message); }
    finally { if (!controller.signal.aborted) setWorking(false); }
  }

  async function older() {
    if (locked || nextOffset === null) return;
    const controller = new AbortController();
    operation.current?.abort(); operation.current = controller;
    setWorking(true); setFault("");
    try {
      const page = await readPage(nextOffset, controller.signal);
      if (controller.signal.aborted) return;
      setHistory(previous => {
        const existing = new Set(previous.map(record => record.id));
        return [...previous, ...items(page).filter(record => !existing.has(record.id))];
      });
      setNextOffset(Number.isSafeInteger(page.next_offset) && page.next_offset > nextOffset ? page.next_offset : null);
    } catch (error) {
      if (!controller.signal.aborted) { setFault((error as Error).message); onFailure(error); }
    } finally { if (!controller.signal.aborted) setWorking(false); }
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!fields || locked || pendingSave.current) return;
    try {
      const observations = observationBody(fields, draft);
      if (!Object.keys(observations).length) { setFault("请先录入至少一项实际观测。"); return; }
      setFault(""); pendingSave.current = true;
      await save(observations);
    } catch (error) { setFault((error as Error).message); }
    finally { pendingSave.current = false; }
  }

  const media = <div className="dr-assist">
    <label className="dr-file-label"><span><FileKey2 size={18} aria-hidden="true" />本地计算安装介质摘要</span>
      <input type="file" aria-label="选择本地介质计算摘要" aria-describedby="dr-file-hint" disabled={locked} onChange={event => {
        const file = event.target.files?.[0]; event.target.value = ""; void digest(file);
      }} />
    </label>
    <p id="dr-file-hint">浏览器可计算最大 64 MiB 的文件。对于更大的文件，在 Windows PowerShell 运行 <code>Get-FileHash -Algorithm SHA256 -LiteralPath "安装包路径"</code>，将 Hash 列填入本地文件 SHA-256。</p>
    {mediaInfo && <div className="dr-media-info"><p>{mediaInfo.message}</p>
      {mediaInfo.architecture && <button type="button" disabled={locked} onClick={() => {
        if (mediaInfo.architecture) {
          update("package_arch", mediaInfo.architecture);
          setFeedback("已按启动程序架构填写安装包架构，请与发布方清单核对。");
        }
      }}>已核对发布清单，采用启动程序架构</button>}
    </div>}
  </div>;
  const instance = <div className="dr-assist">
    <button type="button" aria-describedby="dr-instance-hint" disabled={locked || !nativeProfile}
      onClick={() => { void sample(step === 2 ? "before" : "after"); }}>
      <Cpu size={16} aria-hidden="true" />采集本平台实例标识与系统
    </button>
    <p id="dr-instance-hint">{nativeProfile
      ? "两次标识不同表示响应来自不同进程。多进程或负载均衡也会返回不同标识，请结合该服务的启动记录确认重启。"
      : "请从当前验收服务的启动记录手动填写实例标识。选择蜂巢原生平台后可采集本平台实例。"}
    </p>
  </div>;

  return <>
    <div className="dr-workspace">
      <Panel title="部署验收" extra={changed && <button disabled={locked} onClick={() => start()}><Plus size={16} aria-hidden="true" />新建空白验收</button>}>
        {!fields ? <Notice error>部署验收字段目录不可用，请刷新当前功能。</Notice> : <>
          <div className="dr-wizard-intro">
            <p>可以在重启前保存观测，稍后从历史记录继续。每次保存都会生成一份独立的验收记录。</p>
            {revisionFrom && <p className="dr-provenance">本次从记录 <code>{revisionFrom}</code> 继续填写。</p>}
            <nav className="dr-steps" aria-label="部署验收步骤">{deploymentSteps.map((item, index) => {
              const entered = item.keys.filter(key => draft[key] && draft[key] !== "unknown").length;
              const stepId = `dr-step-${index}`;
              return <button key={item.label} type="button" aria-current={step === index ? "step" : undefined}
                aria-label={`${index + 1}. ${item.label}`} aria-describedby={stepId} disabled={locked} onClick={() => goToStep(index)}>
                <span className="dr-step-number" aria-hidden="true">{index + 1}</span>
                <span className="dr-step-caption"><b>{item.label}</b><small id={stepId}>已填写 {entered} / {item.keys.length} 项</small></span>
              </button>;
            })}</nav>
          </div>
          <form className="dr-form" ref={form} onSubmit={submit}>
            <h4 ref={stepHeading} tabIndex={-1}>{current.label}</h4>
            <DeploymentFormFields step={step} fields={fields} draft={draft} locked={locked} update={update} media={media} instance={instance} />
            <div className="dr-form-footer">
              {fault && <Notice error>{fault}</Notice>}
              <p className="dr-feedback" role="status">{working ? "正在读取观测…" : feedback}</p>
              <div className="dr-form-actions">
                <div>{step > 0 && <button type="button" disabled={locked} onClick={() => goToStep(step - 1)}><ArrowLeft size={16} aria-hidden="true" />上一步</button>}
                  {step < deploymentSteps.length - 1 && <button type="button" disabled={locked} onClick={() => goToStep(step + 1)}>下一步<ArrowRight size={16} aria-hidden="true" /></button>}</div>
                <button type="submit" className="dr-primary" disabled={locked || !changed}><Save size={16} aria-hidden="true" />保存验收记录</button>
              </div>
            </div>
          </form>
        </>}
      </Panel>
      <DeploymentHistory history={history} fields={fields} locked={locked} start={start} nextOffset={nextOffset} older={() => { void older(); }} />
    </div>
    <DeploymentHelp />
  </>;
}
