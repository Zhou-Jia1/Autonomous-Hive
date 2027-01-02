import type { ReactNode } from "react";
import { fieldsForDeployment, sha256Pattern, uuidPattern } from "./deployment-readiness-model";
import type { Observations } from "./deployment-readiness-model";

export type DeploymentFields = NonNullable<ReturnType<typeof fieldsForDeployment>>;

export const deploymentFieldGroups = [
  [
    { name: "发行信息", keys: ["client_arch", "package_arch", "package_kind"] },
    { name: "文件完整性", keys: ["expected_sha256", "actual_sha256"] },
    { name: "安装与启动", keys: ["client_install", "client_launch"] },
  ],
  [
    { name: "服务对象", keys: ["server_profile", "server_os"] },
    { name: "访问与维护身份", keys: ["connection", "authentication"] },
  ],
  [
    { name: "原服务实例", keys: ["instance_before"] },
    { name: "应用访问", keys: ["authorization_before", "page_before"] },
  ],
  [
    { name: "重启与实例", keys: ["restart_confirmed", "instance_after"] },
    { name: "访问与业务验证", keys: ["authorization_after", "page_after", "smoke_after"] },
  ],
] as const;

type Props = {
  step: number; fields: DeploymentFields; draft: Observations; locked: boolean;
  update: (key: string, value: string) => void; media: ReactNode; instance: ReactNode;
};

export function DeploymentFormFields({ step, fields, draft, locked, update, media, instance }: Props) {
  return <div className="dr-groups">{deploymentFieldGroups[step].map(group =>
    <fieldset className="dr-group" key={group.keys[0]}>
      <legend>{group.name}</legend>
      <div className="dr-fields">{group.keys.map(key => {
        const field = fields.get(key)!;
        const help = `deployment-${key}-help`;
        return <label className="dr-field" key={key}>
          <span>{field.label}</span>
          {field.kind === "choice"
            ? <select aria-label={field.label} aria-describedby={help} disabled={locked}
                value={draft[key] || field.default || "unknown"} onChange={event => update(key, event.target.value)}>
                {field.options!.map(option => <option key={option.value} value={option.value}>{option.label}</option>)}
              </select>
            : <input aria-label={field.label} aria-describedby={help} disabled={locked}
                autoComplete="off" spellCheck={false} value={draft[key] || ""}
                pattern={field.kind === "sha256" ? sha256Pattern : uuidPattern}
                maxLength={field.kind === "sha256" ? 64 : 36} onChange={event => update(key, event.target.value)} />}
          <small id={help}>{field.hint}</small>
        </label>;
      })}</div>
      {group.keys[0] === "expected_sha256" && media}
      {(group.keys[0] === "instance_before" || group.keys[0] === "restart_confirmed") && instance}
    </fieldset>)}</div>;
}
