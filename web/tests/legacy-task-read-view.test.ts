import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { afterEach, describe, expect, it } from "vitest";
import { TaskDetail } from "../src/pages/Tasks";
import { beginLegacyControl, clearLegacyControlAttempts } from "../src/pages/legacy-task-read-state";

afterEach(()=>clearLegacyControlAttempts());
const old={id:"root",version:9,status:"completed",title:"OLD-PRIVATE-TITLE",goal:"OLD-PRIVATE-GOAL",artifacts:[{output:"OLD-PRIVATE-REPORT"}]};
const show=(owner="owner-one",id="root")=>renderToStaticMarkup(createElement(TaskDetail,{
  owner,id,revision:0,tasks:[old],back(){},refresh(){},select(){},observe(){},
}));
describe("Legacy read-only task details",()=>{
  it("Does not reuse stale list bodies before a full GET and still allows stop",()=>{
    const html=show();
    expect(html).not.toContain("OLD-PRIVATE");expect(html).not.toContain("Report body");expect(html).not.toContain("View activity");
    expect(html).toContain("Task access status");expect(html).toContain("Pause task");expect(html).toContain("Cancel task");
    expect(html).toContain("Read access denied does not mean execution failed");
  });
  it("Unconfirmed controls remain with their owner and root across remounts",()=>{
    beginLegacyControl("owner-one","root",{action:"pause"});
    expect(show()).toContain("Hive keeps the original requests");
    expect(show("owner-two")).not.toContain("Hive keeps the original requests");
    expect(show("owner-one","other-root")).not.toContain("Hive keeps the original requests");
    expect(show()).toContain("Hive keeps the original requests");
  });
});
