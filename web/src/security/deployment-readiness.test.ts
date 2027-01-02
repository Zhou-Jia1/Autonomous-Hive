import { describe, expect, it } from "vitest";
import {
  changeServerProfile, changeServiceInstance, deploymentSteps, fieldsForDeployment, hashLocalMedia, instanceObservation, maxHashBytes, observationBody, replaceInstallationMedia,
} from "./deployment-readiness-model";

function catalogue() {
  const keys: string[] = deploymentSteps.flatMap(step => [...step.keys] as string[]);
  return { schema_version: 1, fields: keys.map(key => ({
    key, label: key, hint: "",
    kind: key.endsWith("_sha256") ? "sha256" as const : key.startsWith("instance_") ? "uuid" as const : "choice" as const,
    default: key === "server_profile" ? "linux_distribution" : undefined,
    options: [{ value: "unknown", label: "尚未核对" }, { value: "granted", label: "有效" }],
  })) };
}

describe("部署验收表单", () => {
  it("19 个观测集中在四个阶段，目录版本、字段类型或必选项不匹配时关闭录入", () => {
    const schema = catalogue();
    expect(deploymentSteps).toHaveLength(4);
    expect(fieldsForDeployment(schema)?.size).toBe(19);
    expect(fieldsForDeployment({ ...schema, schema_version: 2 })).toBeNull();
    expect(fieldsForDeployment({ ...schema, fields: schema.fields.slice(1) })).toBeNull();
    const wrong = schema.fields.map(item => item.key === "client_arch" ? { ...item, options: [] } : item);
    expect(fieldsForDeployment({ ...schema, fields: wrong })).toBeNull();
  });
  it("复用观测时保留已核对字段、标准化摘要，并去除外部字段", () => {
    const fields = fieldsForDeployment(catalogue())!;
    expect(observationBody(fields, {
      id: "prior", password: "untrusted-test-input", prompt: "free text", authorization_before: "granted",
      page_before: "unknown", expected_sha256: "A".repeat(64), instance_after: "",
    })).toEqual({ expected_sha256: "a".repeat(64), authorization_before: "granted" });
    expect(observationBody(fields, { server_profile: "unknown" })).toEqual({ server_profile: "unknown" });
    expect(observationBody(fields, {})).toEqual({});
  });
  it("输入无效时拒绝形成提交，包含不受支持的枚举和全零实例", () => {
    const fields = fieldsForDeployment(catalogue())!;
    for (const input of [{ actual_sha256: "123" }, { instance_before: "text" },
      { instance_before: "00000000-0000-0000-0000-000000000000" }, { authorization_after: "override" }]) {
      expect(() => observationBody(fields, input)).toThrow();
    }
  });
  it("浏览器本地计算 SHA-256，超出 64 MiB 时在读取文件前返回", async () => {
    expect(await hashLocalMedia(new Blob(["abc"]))).toBe("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    let reads = 0;
    await expect(hashLocalMedia({ size: maxHashBytes + 1, arrayBuffer: async () => { reads++; return new ArrayBuffer(0); } })).rejects.toThrow("64 MiB");
    expect(reads).toBe(0);
  });
  it("项目 API 的实例信息仅填写所选阶段的实例与操作系统", () => {
    const instance = "730d08eb-aae7-4f3f-b2c4-0d6fcb99cb71";
    const data = { source: "hive_api_process", project_access: "granted", server_os: "windows", instance_id: instance };
    expect(instanceObservation("before", data)).toEqual({ instance_before: instance, server_os: "windows" });
    expect(instanceObservation("after", data)).toEqual({ instance_after: instance, server_os: "windows" });
    expect(() => instanceObservation("after", { ...data, source: "other" })).toThrow();
    expect(() => instanceObservation("after", { ...data, project_access: "denied" })).toThrow();
  });
  it("切换服务对象后，客户端和介质观测保留、服务端观测全部重新核对", () => {
    const draft = Object.fromEntries(deploymentSteps.flatMap(step => [...step.keys].map(key => [key, "recorded"])));
    draft.server_profile = "native_hive";
    expect(changeServerProfile(draft, "native_hive")).toBe(draft);
    for (const profile of ["linux_distribution", "unknown"]) {
      expect(changeServerProfile(draft, profile)).toEqual({
        ...Object.fromEntries(deploymentSteps[0].keys.map(key => [key, "recorded"])), server_profile: profile,
      });
    }
  });
  it("首次选包保留发布者摘要以检出不一致；更换已知介质清理依赖旧包的观测", () => {
    const expected = "a".repeat(64), actual = "b".repeat(64), replacement = "c".repeat(64);
    const independent = { client_arch: "arm64", server_profile: "native_hive" };
    const first = replaceInstallationMedia({ ...independent, expected_sha256: expected }, { actual_sha256: actual });
    expect(first).toEqual({ ...independent, expected_sha256: expected, actual_sha256: actual });
    const seen = { ...first, package_kind: "windows_setup", package_arch: "arm64", client_install: "installed",
      client_launch: "ready", server_os: "linux", page_before: "available", restart_confirmed: "observed", smoke_after: "passed" };
    expect(replaceInstallationMedia(seen, { actual_sha256: actual })).toEqual(seen);
    expect(replaceInstallationMedia(seen, { actual_sha256: replacement })).toEqual({ ...independent, actual_sha256: replacement });
    expect(replaceInstallationMedia(seen, { package_kind: "archive" }, true)).toEqual({ ...independent, package_kind: "archive" });
    expect(replaceInstallationMedia({ ...seen, actual_sha256: "" }, {}, true)).toEqual(independent);
  });
  it("采集或手填新实例使对应授权、页面、重启及后续功能观测失效", () => {
    const one = "b521b1c1-7e94-4363-9b17-53b2f300e786", two = "730d08eb-aae7-4f3f-b2c4-0d6fcb99cb71";
    const stable = { connection: "reachable", server_os: "windows" };
    const before = { instance_before: one, page_before: "available", authorization_before: "granted" };
    const steps = { ...stable, ...before, instance_after: two, page_after: "available", authorization_after: "granted", restart_confirmed: "observed", smoke_after: "passed" };
    expect(changeServiceInstance(steps, "before", one)).toEqual(steps);
    expect(changeServiceInstance(steps, "after", two)).toEqual(steps);
    expect(changeServiceInstance(steps, "before", two)).toEqual({ ...stable, instance_before: two });
    expect(changeServiceInstance(steps, "after", one)).toEqual({ ...stable, ...before, instance_after: one });
    expect(changeServiceInstance({ smoke_after: "passed" }, "after", two)).toEqual({ smoke_after: "passed", instance_after: two });
    expect(changeServiceInstance({ smoke_after: "passed", instance_after: "730d" }, "after", two)).toEqual({ smoke_after: "passed", instance_after: two });
  });
});
