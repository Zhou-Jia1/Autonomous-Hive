import { describe, expect, it } from 'vitest';
import * as THREE from 'three';
import { Hive3D } from '../../src/zh/render3d/Hive3D';
import { CombLayout } from '../../src/zh/render/layout';
import { initialHiveState, type AgentView } from '../../src/zh/state/reducer';
import { DEFAULTS } from '../../src/zh/state/settings';

const attributeSizes = { iPos: 3, iDim: 2, iColor: 3, iA: 4, iB: 4, iFlash: 3 } as const;
type AttributeName = keyof typeof attributeSizes;
type Driver = Record<AttributeName, THREE.InstancedBufferAttribute> & {
  cellGeo: THREE.InstancedBufferGeometry; slotH: Float32Array; slotV: Float32Array; slotBorn: Float32Array;
  ensureSlotCapacity?: (count: number) => void; updateCells(dt: number): void;
};
function renderer(layout: CombLayout, agents: Record<string, AgentView>) {
  // Exercise the real buffer/instance writer without creating a WebGL context.
  const driver = Object.create(Hive3D.prototype) as Driver;
  const color = new THREE.Color(1, .5, .1);
  Object.assign(driver, { layout, hive: { ...initialHiveState(), agents }, s: { ...DEFAULTS, showSpare: false },
    slotH: new Float32Array(61), slotV: new Float32Array(61), slotBorn: new Float32Array(61),
    cellGeo: new THREE.InstancedBufferGeometry(), time: 100, celebrate: 0, waveBoost: () => 0,
    tc: { caste: { builder: color } }, anims: new Map(Object.keys(agents).map(id => [id, { glow: .1, fill: 0, flash: 0, shake: 0, flashColor: color }])),
  });
  for (const [name, size] of Object.entries(attributeSizes) as [AttributeName, number][]) {
    driver[name] = new THREE.InstancedBufferAttribute(new Float32Array(61 * size), size);
    driver.cellGeo.setAttribute(name, driver[name]);
  }
  return driver;
}
const bees = (count: number) => Object.fromEntries(Array.from({ length: count }, (_, index) => {
  const id = `native-${index}`;
  return [id, { id, name: id, caste: 'builder', state: 'idle', load: 0, stats: { done: 0, failed: 0, tokens: 0 }, since: 0 } satisfies AgentView];
}));

describe('3D comb instance capacity', () => {
  it.each([500, 1000, 2000])('writes an actual agent instance for all %s bees', count => {
    const agents = bees(count), layout = new CombLayout(); layout.sync(agents, Object.keys(agents));
    const driver = renderer(layout, agents);
    expect(driver.ensureSlotCapacity, '3D buffers must grow with the comb').toBeTypeOf('function');
    driver.ensureSlotCapacity!(layout.all.length);
    driver.slotH.fill(.3); driver.updateCells(0);
    const instances = driver.cellGeo.instanceCount;
    const actual = Array.from({ length: instances }, (_, index) => driver.iA.getW(index)).filter(kind => kind > 0).length;
    expect(actual).toBe(count);
    expect(driver.slotH.length).toBeGreaterThanOrEqual(layout.all.length);
    for (const name of Object.keys(attributeSizes) as AttributeName[]) {
      expect(driver[name].count).toBeGreaterThanOrEqual(instances);
      expect(driver.cellGeo.getAttribute(name)).toBe(driver[name]);
    }
    expect(driver.slotH.length).toBeLessThanOrEqual(2437);
  });

  it('preserves existing animation and attribute values during growth, with no shrinking', () => {
    const driver = renderer(new CombLayout(), {});
    expect(driver.ensureSlotCapacity).toBeTypeOf('function');
    driver.slotH[0] = .5; driver.slotV[1] = .25; driver.slotBorn[2] = 7;
    for (const name of Object.keys(attributeSizes) as AttributeName[]) driver[name].setX(0, .75);
    driver.ensureSlotCapacity!(1261);
    expect(driver.slotH[0]).toBe(.5); expect(driver.slotV[1]).toBe(.25); expect(driver.slotBorn[2]).toBe(7);
    for (const name of Object.keys(attributeSizes) as AttributeName[]) expect(driver[name].getX(0)).toBe(.75);
    const buffers = driver.slotH; driver.ensureSlotCapacity!(50); expect(driver.slotH).toBe(buffers);
  });
});
