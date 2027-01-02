import type { Entity } from "./api";

/** Once a current read denies a universe, queued older list/event data stays hidden. */
export function createTaskCacheScope(initialOwner: string) {
  let owner = initialOwner;
  const denied = new Map<string, Set<string>>();
  const id = (value: unknown) => typeof value === "string" ? value : "";
  function blocked(identifier: unknown): boolean {
    const value = id(identifier);
    return !!value && [...denied.values()].some(family => family.has(value));
  }
  return {
    setOwner(next: string) { if (next !== owner) { owner = next; denied.clear(); } },
    deny(rootId: string, knownTasks: Entity[]) {
      const first = !denied.has(rootId);
      const family = new Set([rootId]);
      for (let before = -1; before !== family.size;) {
        before = family.size;
        for (const task of knownTasks) if (task.root_id === rootId || family.has(id(task.parent_id)) || task.id === rootId) {
          if (id(task.id)) family.add(task.id);
        }
      }
      for (const previous of denied.get(rootId) ?? []) family.add(previous);
      denied.set(rootId, family);
      return first;
    },
    allow(rootId: string): boolean { return denied.delete(rootId); },
    tasks(values: Entity[]) { return values.filter(task => !blocked(task.id) && !blocked(task.root_id)); },
    events(values: Entity[]) { return values.filter(event => !blocked(event.task_id) && !blocked(event.root_id)
      && !blocked(event.payload?.root_id) && !blocked(event.payload?.root_task_id)); },
  };
}
