export const deploymentSteps = [
  { label: "客户端与介质", keys: ["client_arch", "package_arch", "package_kind", "expected_sha256", "actual_sha256", "client_install", "client_launch"] },
  { label: "服务环境与连接", keys: ["server_profile", "server_os", "connection", "authentication"] },
  { label: "重启前观测", keys: ["instance_before", "authorization_before", "page_before"] },
  { label: "重启后验收", keys: ["restart_confirmed", "instance_after", "authorization_after", "page_after", "smoke_after"] },
] as const;

export type Observations = Record<string, string>;
type Field = { key: string; label: string; hint: string; kind: "choice" | "sha256" | "uuid"; default?: string; options?: { value: string; label: string }[] };
type Schema = { schema_version?: number; fields?: Field[] };
export const sha256Pattern = "[0-9a-fA-F]{64}";
export const uuidPattern = "[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}";
export const maxHashBytes = 64 * 1024 * 1024;

export function fieldsForDeployment(schema?: Schema): Map<string, Field> | null {
  if (schema?.schema_version !== 1 || !Array.isArray(schema.fields)) return null;
  const fields = new Map<string, Field>();
  for (const { keys } of deploymentSteps) {
    for (const key of keys) {
      const field = schema.fields.find(item => item.key === key);
      const kind = key.endsWith("_sha256") ? "sha256" : key.startsWith("instance_") ? "uuid" : "choice";
      if (!field || !field.label || field.kind !== kind) return null;
      if (kind === "choice" && !field.options?.some(item => item.value === "unknown")) return null;
      fields.set(key, field);
    }
  }
  return fields;
}

// Only the known observation fields are copied into a new assessment.
export function observationBody(fields: Map<string, Field>, draft: Record<string, unknown>): Observations {
  const result: Observations = {};
  for (const [key, field] of fields) {
    const input = draft[key];
    if (input === undefined || input === null || input === "" || (input === "unknown" && !field.default)) continue;
    if (typeof input !== "string") throw new Error(`${field.label}格式错误。`);
    const value = input.trim();
    if (!value) continue;
    if (field.kind === "choice") {
      if (!field.options?.some(option => option.value === value)) throw new Error(`请重新选择${field.label}。`);
      result[key] = value;
    } else {
      const pattern = field.kind === "sha256" ? sha256Pattern : uuidPattern;
      if (!new RegExp(`^${pattern}$`).test(value)) throw new Error(`请填写有效的${field.label}。`);
      if (field.kind === "uuid" && /^0{8}-0{4}-0{4}-0{4}-0{12}$/.test(value)) throw new Error(`${field.label}不能使用全零标识。`);
      result[key] = value.toLowerCase();
    }
  }
  return result;
}

export async function hashLocalMedia(media: Pick<Blob, "arrayBuffer" | "size">): Promise<string> {
  if (media.size > maxHashBytes) throw new Error("文件超过 64 MiB，可手动填写已核对的实际 SHA-256。");
  const bytes = await media.arrayBuffer();
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, "0")).join("");
}

export function changeServerProfile(draft: Observations, profile: string, defaultProfile = "linux_distribution"): Observations {
  if ((draft.server_profile || defaultProfile) === profile) return draft;
  // A page, grant, connection or process observed for the old service cannot attest to the new service.
  const next: Observations = { server_profile: profile };
  for (const key of deploymentSteps[0].keys) {
    if (draft[key]) next[key] = draft[key];
  }
  return next;
}

const sameValue = (left: string | undefined, right: string) => (left || "").trim().toLowerCase() === right.trim().toLowerCase();

export function replaceInstallationMedia(draft: Observations, input: Observations, knownMedia = false): Observations {
  if (input.actual_sha256 && sameValue(draft.actual_sha256, input.actual_sha256)) return { ...draft, ...input };
  const next: Observations = { ...input };
  const established = knownMedia || new RegExp(`^${sha256Pattern}$`).test(draft.actual_sha256 || "");
  if (draft.client_arch) next.client_arch = draft.client_arch;
  if (draft.server_profile) next.server_profile = draft.server_profile;
  if (!established) {
    if (draft.expected_sha256) next.expected_sha256 = draft.expected_sha256;
    for (const key of ["package_arch", "package_kind"]) if (draft[key] && !(key in input)) next[key] = draft[key];
  }
  return next;
}

export function changeServiceInstance(draft: Observations, phase: "before" | "after", value: string): Observations {
  const key = `instance_${phase}`;
  const next = { ...draft, [key]: value };
  if (!new RegExp(`^${uuidPattern}$`).test(draft[key] || "") || sameValue(draft[key], value)) return next;
  const invalidated = ["restart_confirmed", "authorization_after", "page_after", "smoke_after"];
  if (phase === "before") invalidated.push("authorization_before", "page_before", "instance_after");
  for (const name of invalidated) delete next[name];
  return next;
}

export function instanceObservation(phase: "before" | "after", sample: Record<string, unknown>): Observations {
  if (typeof sample.instance_id !== "string" || !new RegExp(`^${uuidPattern}$`).test(sample.instance_id)
      || !["linux", "windows", "other"].includes(String(sample.server_os))
      || sample.source !== "hive_api_process" || sample.project_access !== "granted") {
    throw new Error("服务未返回有效的项目实例观测。");
  }
  return { [`instance_${phase}`]: sample.instance_id.toLowerCase(), server_os: String(sample.server_os) };
}
