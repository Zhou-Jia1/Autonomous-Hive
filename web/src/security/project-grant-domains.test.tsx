import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it, vi } from "vitest";
import { ProjectForm, projectDomainDeniedMessage } from "./forms";
import { projectTarget, targetDraft, urlWithDomain } from "./ProjectHttpTargets";
import { emptyCatalog, type Row } from "./model";

const grants = [
  { id: "online", tools: ["security.check.execute"], domains: ["docs.example.test", "*.team.example.test"] },
  { id: "offline", tools: ["security.check.execute"], domains: [] },
];

function renderForm(environment: string, grantId: string, available: Row[] = grants, error = "") {
  return renderToStaticMarkup(<ProjectForm
    owner="tenant:owner" catalog={{ ...emptyCatalog, grants: available }} project={{ environment, grant_id: grantId }}
    busy={false} error={error} close={vi.fn()} save={vi.fn()} failure={vi.fn()}
  />);
}

describe("项目表单中的域名授权", () => {
  it("展示选中 HTTP 授权的域名及原有通配模式", () => {
    const html = renderForm("authorized_http", "online");
    expect(html).toContain("当前授权域名");
    expect(html).toContain("docs.example.test、*.team.example.test");
    expect(html).toContain('<option value="docs.example.test">');
    expect(html).not.toContain('<option value="*.team.example.test">');
    expect(html).not.toContain("域名列表为空");
  });

  it("空域名授权显示草稿选项，不混入另一条授权的域名", () => {
    const html = renderForm("authorized_http", "offline");
    expect(html).toContain("所选授权的域名列表为空");
    expect(html).toContain("请选择覆盖目标的已有授权");
    expect(html).not.toContain("确认域名授权");
    expect(html).not.toContain("docs.example.test");
  });

  it("新建时默认提供离线草稿，即便没有执行授权", () => {
    const html = renderToStaticMarkup(<ProjectForm owner="t:u" catalog={emptyCatalog} busy={false}
      error="" close={vi.fn()} save={vi.fn()} failure={vi.fn()} />);
    expect(html).toContain("保存并检查配置");
    expect(html).toContain("打开已保存草稿");
    expect(html).not.toContain('name="grant_id"');
    expect(html).not.toContain("允许的路径前缀");
    expect(html).not.toContain("尚无有效授权");
  });

  it.each(["source", "lab"])("%s 项目不提示配置 HTTP 域名", environment => {
    for (const [grantId, available] of [["online", grants], ["offline", grants], ["", []]] as const) {
      const html = renderForm(environment, grantId, [...available]);
      expect(html).not.toContain("域名");
    }
  });

  it("单次填写 URL 会将该路径用于检查，仅显式修改路径时覆盖", () => {
    const target = { ...targetDraft(), url: "https://docs.example.test/products/app?q=1" };
    expect(projectTarget(target).path_prefix).toBe("/products/app");
    expect(projectTarget({ ...target, pathOverride: "/products" }).path_prefix).toBe("/products");
    expect(projectTarget({ ...target, pathOverride: "" }).path_prefix).toBe("");
    expect(projectTarget(targetDraft({ url: "https://docs.example.test/", path_prefix: "/restricted" })).path_prefix)
      .toBe("/restricted");
  });

  it("选用域名只替换主机，保留协议、端口与路径，不带上旧站点查询或片段", () => {
    expect(urlWithDomain("", "new.example.test")).toBe("https://new.example.test/");
    expect(urlWithDomain("http://old.example.test:8443/base?a=1#section", "new.example.test"))
      .toBe("http://new.example.test:8443/base");
    expect(urlWithDomain("https://user:secret@old.example.test/old", "new.example.test"))
      .toBe("https://new.example.test/");
  });

  it("域名拒绝保留可执行的改正提示，其他服务端错误如实显示", () => {
    const error = projectDomainDeniedMessage;
    expect(renderForm("authorized_http", "online", grants, error)).toContain("目标域名超出当前授权");
    expect(renderForm("lab", "online", grants, error)).not.toContain("域名");
    expect(renderForm("authorized_http", "online", grants, "当前授权已撤销。")).toContain("当前授权已撤销。");
  });
});
