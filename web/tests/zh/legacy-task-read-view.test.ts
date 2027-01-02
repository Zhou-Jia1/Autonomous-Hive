import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it } from "vitest";
import { TaskDetail } from "../../src/zh/pages/Tasks";
import { beginLegacyControl, clearLegacyControlAttempts } from "../../src/zh/pages/legacy-task-read-state";

afterEach(()=>clearLegacyControlAttempts());
const old={id:"root",version:9,status:"completed",title:"OLD-PRIVATE-TITLE",goal:"OLD-PRIVATE-GOAL",artifacts:[{output:"OLD-PRIVATE-REPORT"}]};
const show=(owner="owner-one",id="root")=>renderToStaticMarkup(createElement(TaskDetail,{
  owner,id,revision:0,tasks:[old],back(){},refresh(){},select(){},observe(){},
}));
describe("Legacy详情只读容器",()=>{
  it("首个当前fullGET之前不从App旧task列表回填正文，独立停止仍可办理",()=>{
    const html=show();
    expect(html).not.toContain("OLD-PRIVATE");expect(html).not.toContain("报告正文");expect(html).not.toContain("查看蜂巢工作");
    expect(html).toContain("当前任务读取状态");expect(html).toContain("暂停任务");expect(html).toContain("取消任务");
    expect(html).toContain("读取被拒绝不代表任务执行失败");
  });
  it("未知控制只在原owner/Root出现，不因只读容器重建丢弃或跨Root显示",()=>{
    beginLegacyControl("owner-one","root",{action:"pause"});
    expect(show()).toContain("系统保留原请求");
    expect(show("owner-two")).not.toContain("系统保留原请求");
    expect(show("owner-one","other-root")).not.toContain("系统保留原请求");
    expect(show()).toContain("系统保留原请求");
  });
});
