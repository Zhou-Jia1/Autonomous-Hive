import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { ProjectGrantSummary } from "./ProjectDomainApproval";
import { DraftReceipt, draftName } from "./ProjectDrafts";

describe("项目录入与配置回执", () => {
  it("授权摘要只读，无法修改已有授权", () => {
    const html = renderToStaticMarkup(<ProjectGrantSummary domains={["approved.example.test"]} />);
    expect(html).toContain("approved.example.test");
    expect(html).not.toMatch(/<button|<input|<form/);
  });
  it("配置回执使用服务端结果", () => {
    const html = renderToStaticMarkup(<DraftReceipt draft={{ input_review: {
      mode: "offline", network_requests: 0, status: "completed",
      targets: [{ host: "example.test", notes: ["服务端检查的具体说明"] }]
    } }} />);
    expect(html).toContain("服务端检查的具体说明");
    expect(html).toContain("草稿已保存，尚未启动测试");
    expect(html).toContain("仅核对录入配置，未访问目标");
  });
  it("缺少离线回执或错误网络数时不宣称完成检查", () => {
    for (const input_review of [null, { mode: "offline", network_requests: 2, status: "completed", targets: [] }]) {
      const html = renderToStaticMarkup(<DraftReceipt draft={{ input_review }} />);
      expect(html).toContain("尚未返回");
      expect(html).not.toContain("仅核对录入配置");
    }
  });
  it("项目名称支持显式设置和已有输入回填", () => {
    expect(draftName("", "文档要求", [{ url: "https://example.test/app" }], "authorized_http")).toBe("example.test");
    expect(draftName("指定项目", "文档要求", [], "lab")).toBe("指定项目");
    expect(draftName("", "核对交付\n下一行", [], "source")).toBe("核对交付");
  });
});
