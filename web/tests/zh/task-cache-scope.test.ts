import { describe, expect, it } from "vitest";
import { createTaskCacheScope } from "../../src/zh/task-cache-scope";

describe("失权任务宇宙的页面缓存边界", () => {
  const tasks = [{ id: "root", title: "PRIVATE_TITLE" }, { id: "child", parent_id: "root" }, { id: "leaf", parent_id: "child" }, { id: "other", root_id: "other" }];
  it("已知子树及迟到列表中的新同根任务都不重现旧私有资料，其他宇宙保留", () => {
    const scope = createTaskCacheScope("tenant:user"); scope.deny("root", tasks);
    expect(scope.tasks(tasks)).toEqual([tasks[3]]);
    expect(scope.tasks([{ id: "new-child", root_id: "root" }, { id: "other" }])).toEqual([{ id: "other" }]);
    expect(scope.events([{ id: 1, task_id: "root" }, { id: 2, task_id: "leaf" }, { id: 3, payload: { root_task_id: "root" } }, { id: 4, task_id: "other" }])).toEqual([{ id: 4, task_id: "other" }]);
  });
  it("只有实际当前完整读取成功才解除本根禁用，不因一次列表返回而解除", () => {
    const scope = createTaskCacheScope("tenant:user"); expect(scope.deny("root", tasks)).toBe(true);
    expect(scope.deny("root", tasks)).toBe(false);
    expect(scope.tasks(tasks)).toEqual([tasks[3]]); expect(scope.tasks(tasks)).toEqual([tasks[3]]);
    expect(scope.allow("other")).toBe(false); expect(scope.allow("root")).toBe(true); expect(scope.tasks(tasks)).toEqual(tasks);
    expect(scope.deny("root", tasks)).toBe(true);
  });
  it("跨身份不携带旧用户的禁用状态，同身份重复刷新保留它", () => {
    const scope = createTaskCacheScope("tenant:user"); scope.deny("root", tasks); scope.setOwner("tenant:user");
    expect(scope.tasks(tasks)).toEqual([tasks[3]]); scope.setOwner("tenant:other"); expect(scope.tasks(tasks)).toEqual(tasks);
  });
});
