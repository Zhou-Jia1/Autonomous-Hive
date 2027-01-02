import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import DeploymentHelp, { findDeploymentSymptoms } from "./DeploymentHelp";

describe("部署自助排障", () => {
  it("全角错误码、大小写和多词查询均能匹配对应条目", () => {
    expect(findDeploymentSymptoms("  ４０４  链接  ").map(item => item.title)).toEqual(["发布链接返回 404"]);
    expect(findDeploymentSymptoms("  aRm64   包型").map(item => item.title)).toEqual(["下载的包与操作系统或 CPU 不匹配"]);
    expect(findDeploymentSymptoms("显示运行成功 ４０４")).toEqual([]);
  });

  it("范围和症状同时筛选，授权被拒与账号未登录各有独立核验标准", () => {
    expect(findDeploymentSymptoms("403", "助理设置")).toEqual([]);
    expect(findDeploymentSymptoms("403", "服务与授权")[0]?.evidence).toContain("拒绝记录为拒绝");
    expect(findDeploymentSymptoms("401", "服务与授权")[0]?.evidence).toContain("本人账号完成一次登录");
  });

  it("从默认折叠的帮助可到达服务健康入口和助理工作要求模板", () => {
    const html = renderToStaticMarkup(<DeploymentHelp />);
    expect(html).toContain('href="/api/health"');
    expect(html).toContain('href="/assistant/"');
    expect(html).toContain("助理设置 → 工作要求");
    expect(html).not.toContain("<details open");
    expect(html.match(/<dt>核验依据<\/dt>/g)).toHaveLength(18);
    expect(html.match(/<dt>排查操作<\/dt>/g)).toHaveLength(18);
    expect(html).toMatch(/<textarea[^>]*readOnly/i);
  });

  it("按四类展示所有症状，并保留可用键盘展开的原生控件", () => {
    const html = renderToStaticMarkup(<DeploymentHelp />);
    const categories = ["下载与发布包", "安装与桌面启动", "助理设置", "服务与授权"] as const;
    expect(categories.map(category => findDeploymentSymptoms("", category).length)).toEqual([4, 6, 3, 5]);
    for (const category of categories) {
      expect(html).toContain(`<h3>${category}</h3>`);
    }
    expect(html.match(/<details class="deployment-help-symptom"><summary>/g)).toHaveLength(18);
    expect(html).toContain('role="status">找到 18 个症状');
  });
});
