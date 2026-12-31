import { describe, expect, it } from "vitest";
import { createTaskCacheScope } from "../src/task-cache-scope";

describe("Page cache after a task loses access", () => {
  const tasks = [{ id: "root", title: "PRIVATE_TITLE" }, { id: "child", parent_id: "root" }, { id: "leaf", parent_id: "child" }, { id: "other", root_id: "other" }];
  it("Hides known and late same-root descendants but keeps unrelated tasks", () => {
    const scope = createTaskCacheScope("tenant:user"); scope.deny("root", tasks);
    expect(scope.tasks(tasks)).toEqual([tasks[3]]);
    expect(scope.tasks([{ id: "new-child", root_id: "root" }, { id: "other" }])).toEqual([{ id: "other" }]);
    expect(scope.events([{ id: 1, task_id: "root" }, { id: 2, task_id: "leaf" }, { id: 3, payload: { root_task_id: "root" } }, { id: 4, task_id: "other" }])).toEqual([{ id: 4, task_id: "other" }]);
  });
  it("Only a full successful read of this root restores access", () => {
    const scope = createTaskCacheScope("tenant:user"); expect(scope.deny("root", tasks)).toBe(true);
    expect(scope.deny("root", tasks)).toBe(false);
    expect(scope.tasks(tasks)).toEqual([tasks[3]]); expect(scope.tasks(tasks)).toEqual([tasks[3]]);
    expect(scope.allow("other")).toBe(false); expect(scope.allow("root")).toBe(true); expect(scope.tasks(tasks)).toEqual(tasks);
    expect(scope.deny("root", tasks)).toBe(true);
  });
  it("Keeps denial across refreshes but clears it on account change", () => {
    const scope = createTaskCacheScope("tenant:user"); scope.deny("root", tasks); scope.setOwner("tenant:user");
    expect(scope.tasks(tasks)).toEqual([tasks[3]]); scope.setOwner("tenant:other"); expect(scope.tasks(tasks)).toEqual(tasks);
  });
});
