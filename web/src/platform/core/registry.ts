// Central entity registry: every business object, its owning system, and the
// helpers that derive lifecycle actions, editable fields and API paths.
import { COMMERCE, OFFICE, PLATFORM } from "./entities/channels.ts";
import { FINANCE } from "./entities/finance.ts";
import { MASTER } from "./entities/master.ts";
import { MFG } from "./entities/mfg.ts";
import { OPERATIONS } from "./entities/operations.ts";
import { PEOPLE } from "./entities/people.ts";
import { SALES } from "./entities/sales.ts";
import { SUPPLY } from "./entities/supply.ts";
import { editableStates } from "./meta.ts";
import type { EntityDef, FieldDef, TransitionDef } from "./types.ts";

export const ENTITIES: EntityDef[] = [...MASTER, ...SALES, ...SUPPLY, ...MFG, ...FINANCE, ...PEOPLE, ...OPERATIONS, ...COMMERCE, ...OFFICE, ...PLATFORM];

const BY_KEY = new Map(ENTITIES.map((e) => [e.key, e]));
const BY_PATH = new Map(ENTITIES.map((e) => [e.path, e]));

export function entityDef(key: string): EntityDef {
  const def = BY_KEY.get(key);
  if (!def) throw new Error(`未知业务对象 ${key}`);
  return def;
}
export function maybeEntity(key: string): EntityDef | undefined {
  return BY_KEY.get(key);
}
export function entityByPath(path: string): EntityDef | undefined {
  return BY_PATH.get(path);
}

export const API_PREFIX = "/api/platform/v1";

export function field(def: EntityDef, key: string): FieldDef | undefined {
  return def.fields.find((f) => f.key === key) ?? def.lines?.fields.find((f) => f.key === key);
}

/** Resolve "@next" and "" (no state change) transition targets. */
export function targetState(def: EntityDef, transition: TransitionDef, from: string): string {
  if (transition.to === "") return from;
  if (transition.to === "@next") {
    const states = Object.keys(def.lifecycle!.states);
    const index = states.indexOf(from);
    return states[index + 1] ?? from;
  }
  return transition.to;
}

export function transitionsFrom(def: EntityDef, state: string): TransitionDef[] {
  return def.lifecycle?.transitions.filter((t) => t.from.includes(state)) ?? [];
}

export function stateEditable(def: EntityDef, state: string): boolean {
  const states = editableStates(def.lifecycle);
  return states.has("*") || states.has(state);
}

export function permissionFor(def: EntityDef, transition: TransitionDef): string {
  return transition.permission ?? `${def.key}:${transition.action}`;
}

export function stateLabel(def: EntityDef, state: string): string {
  return def.lifecycle?.states[state]?.label ?? state;
}

/** Entities grouped by system for navigation and contract generation. */
export function entitiesBySystem(): Record<string, EntityDef[]> {
  const out: Record<string, EntityDef[]> = {};
  for (const def of ENTITIES) (out[def.system] ??= []).push(def);
  return out;
}
