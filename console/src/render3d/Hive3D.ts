/**
 * Hive3D — WebGL renderer for the colony.
 *
 * The comb is a field of glass hexagonal prisms. A prism rises with its
 * agent's workload and fills with glowing honey as its task progresses.
 * Messages arc over the comb as comets, busy agents are surrounded by a
 * buzzing swarm, the orchestrator broadcasts through a light column, and
 * heartbeats / consensus outcomes roll across the floor as shockwaves.
 * Everything that moves is driven by protocol events.
 */
import * as THREE from 'three';
import { EffectComposer } from 'three/addons/postprocessing/EffectComposer.js';
import { OutputPass } from 'three/addons/postprocessing/OutputPass.js';
import { RenderPass } from 'three/addons/postprocessing/RenderPass.js';
import { ShaderPass } from 'three/addons/postprocessing/ShaderPass.js';
import { UnrealBloomPass } from 'three/addons/postprocessing/UnrealBloomPass.js';
import type { Caste, HiveEvent, MessageKind } from '../protocol/schema';
import { ActivityField } from '../render/field';
import { CORNERS, fromPixel } from '../render/hex';
import { drawGlyph } from '../render/HiveRenderer';
import { CombLayout, MAX_COMB_SLOTS, type Slot } from '../render/layout';
import { PALETTES, type Palette, type RGB } from '../render/palette';
import type { Insets, RendererHooks, StageRenderer } from '../render/types';
import type { AgentView, HiveState } from '../state/reducer';
import type { VisualSettings } from '../state/settings';
import { LabelLayer, type LabelSpec } from './labels';
import { LinePool, PointsPool } from './particles';
import { CameraRig } from './rig';
import {
  BEACON_FRAG,
  BEACON_VERT,
  CELL_FRAG,
  CELL_VERT,
  FinishShader,
  GROUND_FRAG,
  GROUND_VERT,
  MARKER_FRAG,
  MARKER_VERT,
  MAX_WAVES,
} from './shaders';

const CASTE_INDEX: Record<Caste, number> = { orchestrator: 0, scout: 1, forager: 2, builder: 3, guard: 4, keeper: 5 };
const CASTE_LIST: Caste[] = ['orchestrator', 'scout', 'forager', 'builder', 'guard', 'keeper'];

const HEIGHT: Record<AgentView['state'], number> = {
  idle: 0.3,
  thinking: 0.55,
  acting: 0.78,
  waiting: 0.5,
  blocked: 0.42,
  paused: 0.16,
  offline: 0.1,
};
const GLOW: Record<AgentView['state'], number> = {
  idle: 0.05,
  thinking: 0.45,
  acting: 0.95,
  waiting: 0.3,
  blocked: 0.7,
  paused: 0,
  offline: 0,
};
const ACT: Record<AgentView['state'], number> = {
  idle: 0.06,
  thinking: 0.55,
  acting: 1,
  waiting: 0.32,
  blocked: 0.45,
  paused: 0,
  offline: 0,
};
const ORC_HEIGHT = 1.9;
const SPARE_HEIGHT = 0.05;

interface AgentAnim {
  glow: number;
  fill: number;
  act: number;
  flash: number;
  flashColor: THREE.Color;
  lastFlash: number;
  shake: number;
  activity: number;
}

interface Flight {
  from: string;
  to: string;
  t: number;
  dur: number;
  color: THREE.Color;
  weight: number;
  arrived: boolean;
  kind: MessageKind;
  lift: number;
}

interface Wave {
  x: number;
  z: number;
  t: number;
  speed: number;
  life: number;
  width: number;
  strength: number;
  color: THREE.Color;
  cellBoost: number;
}

interface Link {
  a: string;
  b: string;
  heat: number;
  color: THREE.Color;
}

const lin = (c: RGB) => new THREE.Color().setRGB(c[0] / 255, c[1] / 255, c[2] / 255, THREE.SRGBColorSpace);
const clamp01 = (v: number) => (v < 0 ? 0 : v > 1 ? 1 : v);
const hash = (s: string) => {
  let h = 2166136261;
  for (let i = 0; i < s.length; i++) h = Math.imul(h ^ s.charCodeAt(i), 16777619);
  return h >>> 0;
};
const mulberry = (seed: number) => () => {
  seed = (seed + 0x6d2b79f5) >>> 0;
  let t = Math.imul(seed ^ (seed >>> 15), seed | 1);
  t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};

interface ThemeColors {
  pal: Palette;
  caste: Record<Caste, THREE.Color>;
  message: Record<MessageKind, THREE.Color>;
  ok: THREE.Color;
  fail: THREE.Color;
  vote: THREE.Color;
  select: THREE.Color;
  bg: THREE.Color;
  spare: THREE.Color;
  grid: THREE.Color;
  pool: THREE.Color;
  dust: THREE.Color;
  vignette: THREE.Color;
}

function themeColors(pal: Palette): ThemeColors {
  const caste = Object.fromEntries(CASTE_LIST.map((c) => [c, lin(pal.caste[c])])) as Record<Caste, THREE.Color>;
  const message = Object.fromEntries(Object.entries(pal.message).map(([k, v]) => [k, lin(v)])) as Record<MessageKind, THREE.Color>;
  const day = pal.name === 'day';
  return {
    pal,
    caste,
    message,
    ok: lin(pal.ok),
    fail: lin(pal.fail),
    vote: lin(pal.vote),
    select: lin(pal.select),
    bg: new THREE.Color(pal.bg),
    spare: day ? lin([150, 128, 96]) : lin([120, 96, 64]),
    grid: day ? lin([150, 120, 80]) : lin([255, 205, 140]),
    pool: lin(pal.bloom),
    dust: lin(pal.mote),
    vignette: day ? lin([200, 186, 160]) : new THREE.Color(0, 0, 0),
  };
}

export class Hive3D implements StageRenderer {
  private renderer: THREE.WebGLRenderer;
  private scene = new THREE.Scene();
  private camera = new THREE.PerspectiveCamera(34, 1, 0.1, 500);
  private composer: EffectComposer;
  private bloom: UnrealBloomPass;
  private finish: ShaderPass;
  private rig = new CameraRig();
  private raycaster = new THREE.Raycaster();

  private s: VisualSettings;
  private tc: ThemeColors;
  private layout = new CombLayout();
  private hive: HiveState;
  private agentsRef: unknown = null;
  private anims = new Map<string, AgentAnim>();

  // per-slot animation (index = position in layout.all, which is append-only)
  private slotH = new Float32Array(this.layout.all.length);
  private slotV = new Float32Array(this.layout.all.length);
  private slotBorn = new Float32Array(this.layout.all.length);
  private slotIndex = new Map<string, number>();

  // scene parts
  private cellGeo: THREE.InstancedBufferGeometry;
  private cellMat: THREE.ShaderMaterial;
  private iPos: THREE.InstancedBufferAttribute;
  private iDim: THREE.InstancedBufferAttribute;
  private iColor: THREE.InstancedBufferAttribute;
  private iA: THREE.InstancedBufferAttribute;
  private iB: THREE.InstancedBufferAttribute;
  private iFlash: THREE.InstancedBufferAttribute;
  private groundMat: THREE.ShaderMaterial;
  private beacon = new THREE.Group();
  private beaconMats: THREE.ShaderMaterial[] = [];
  private markers: { mesh: THREE.Mesh; mat: THREE.ShaderMaterial }[] = [];
  private shared = {
    uScale: { value: 400 },
    uFogDensity: { value: 0.012 },
  };
  private comets: PointsPool;
  private swarm: PointsPool;
  private dust: PointsPool;
  private routes: LinePool;
  private glyphTex: THREE.CanvasTexture;
  private field = new ActivityField(128);
  private fieldTex: THREE.CanvasTexture;
  private labels: LabelLayer;

  // simulation of visuals
  private flights: Flight[] = [];
  private waves: Wave[] = [];
  private links = new Map<string, Link>();
  private voting = new Map<string, string>();
  private swarmSeeds: Float32Array;
  private dustSeeds: Float32Array;
  private beaconPulse = 9;
  private beaconLevel = 0;
  private celebrate = 0;

  // timing / state
  private W = 1;
  private H = 1;
  private dpr = 1;
  private insets: Insets = { left: 0, right: 0, top: 0, bottom: 0 };
  private time = 0;
  private clock = 0;
  private frameN = 0;
  private last = 0;
  private raf = 0;
  private running = false;
  private intro = true;
  private reducedMotion = false;
  private selected: string | null = null;
  private highlighted: string | null = null;
  private hover: string | null = null;
  private centre = new THREE.Vector3();
  private radius = 8;
  private fitDist = 40;
  private fieldCover = '';

  // director
  private manualUntil = 0;
  private hoverHoldUntil = 0;
  private nextShot = 6;
  private lastShotAt = 0;
  private lastFocus: string | null = null;
  private shotKind: 'wide' | 'focus' | 'district' | 'top' | 'low' = 'wide';

  // perf
  private frameEma = 1 / 60;
  private quality = 2;
  private slowFor = 0;
  private fastFor = 0;

  // input
  private pointers = new Map<number, { x: number; y: number }>();
  private drag: { x: number; y: number; moved: boolean; pan: boolean } | null = null;
  private pinch: { d: number; dist: number; mx: number; my: number } | null = null;
  private ro: ResizeObserver;
  private offs: (() => void)[] = [];
  private tmpV = new THREE.Vector3();

  constructor(
    private canvas: HTMLCanvasElement,
    private getHive: () => HiveState,
    settings: VisualSettings,
    private hooks: RendererHooks = {},
  ) {
    this.s = settings;
    this.tc = themeColors(PALETTES[settings.theme]);
    this.hive = getHive();
    this.renderer = new THREE.WebGLRenderer({ canvas, antialias: false, alpha: false, powerPreference: 'high-performance' });
    this.renderer.outputColorSpace = THREE.SRGBColorSpace;

    try {
      const mq = matchMedia('(prefers-reduced-motion: reduce)');
      this.reducedMotion = mq.matches;
      const onMq = () => (this.reducedMotion = mq.matches);
      mq.addEventListener('change', onMq);
      this.offs.push(() => mq.removeEventListener('change', onMq));
    } catch {
      /* ignore */
    }

    // --- cells -------------------------------------------------------
    this.glyphTex = makeGlyphAtlas();
    this.cellGeo = makePrismGeometry();
    const inst = (n: number) => {
      const a = new THREE.InstancedBufferAttribute(new Float32Array(this.slotH.length * n), n);
      a.setUsage(THREE.DynamicDrawUsage);
      return a;
    };
    this.iPos = inst(3);
    this.iDim = inst(2);
    this.iColor = inst(3);
    this.iA = inst(4);
    this.iB = inst(4);
    this.iFlash = inst(3);
    this.cellGeo.setAttribute('iPos', this.iPos);
    this.cellGeo.setAttribute('iDim', this.iDim);
    this.cellGeo.setAttribute('iColor', this.iColor);
    this.cellGeo.setAttribute('iA', this.iA);
    this.cellGeo.setAttribute('iB', this.iB);
    this.cellGeo.setAttribute('iFlash', this.iFlash);
    this.cellGeo.instanceCount = 0;
    this.cellMat = new THREE.ShaderMaterial({
      vertexShader: CELL_VERT,
      fragmentShader: CELL_FRAG,
      uniforms: {
        uTime: { value: 0 },
        uDay: { value: 0 },
        uGlowMul: { value: 1 },
        uFail: { value: new THREE.Color() },
        uSelect: { value: new THREE.Color() },
        uSpare: { value: new THREE.Color() },
        uGlyphs: { value: this.glyphTex },
        uFogColor: { value: new THREE.Color() },
        uFogDensity: this.shared.uFogDensity,
      },
    });
    const cells = new THREE.Mesh(this.cellGeo, this.cellMat);
    cells.frustumCulled = false;
    this.scene.add(cells);

    // --- ground ------------------------------------------------------
    this.fieldTex = new THREE.CanvasTexture(this.field.canvas);
    this.fieldTex.colorSpace = THREE.SRGBColorSpace;
    this.fieldTex.minFilter = THREE.LinearFilter;
    this.groundMat = new THREE.ShaderMaterial({
      vertexShader: GROUND_VERT,
      fragmentShader: GROUND_FRAG,
      uniforms: {
        uDay: { value: 0 },
        uGridAlpha: { value: 0.3 },
        uFieldStrength: { value: 1 },
        uGrid: { value: new THREE.Color() },
        uPool: { value: new THREE.Color() },
        uCenter: { value: new THREE.Vector3() },
        uRadius: { value: 8 },
        uFieldRect: { value: new THREE.Vector4(-10, -10, 20, 0) },
        uField: { value: this.fieldTex },
        uWaves: { value: Array.from({ length: MAX_WAVES }, () => new THREE.Vector4()) },
        uWaveCol: { value: Array.from({ length: MAX_WAVES }, () => new THREE.Vector4()) },
        uWaveCount: { value: 0 },
        uFogColor: { value: new THREE.Color() },
        uFogDensity: this.shared.uFogDensity,
      },
    });
    const ground = new THREE.Mesh(new THREE.PlaneGeometry(400, 400), this.groundMat);
    ground.rotation.x = -Math.PI / 2;
    ground.renderOrder = -1;
    this.scene.add(ground);

    // --- beacon ------------------------------------------------------
    for (const [radius, core, intensity] of [
      [0.62, 0.0, 0.55],
      [0.16, 0.9, 1.0],
    ] as const) {
      const mat = new THREE.ShaderMaterial({
        vertexShader: BEACON_VERT,
        fragmentShader: BEACON_FRAG,
        uniforms: {
          uTime: { value: 0 },
          uColor: { value: new THREE.Color() },
          uPulse: { value: 9 },
          uIntensity: { value: intensity },
          uCore: { value: core },
        },
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
        side: THREE.DoubleSide,
      });
      const geo = new THREE.CylinderGeometry(radius, radius * 0.7, 26, 24, 1, true);
      geo.translate(0, 13, 0);
      const mesh = new THREE.Mesh(geo, mat);
      mesh.userData.intensity = intensity;
      this.beacon.add(mesh);
      this.beaconMats.push(mat);
    }
    this.scene.add(this.beacon);

    // --- markers (selection / consensus rings on the floor) ----------
    for (let i = 0; i < 16; i++) {
      const geo = new THREE.RingGeometry(1.06, 1.16, 6, 1, Math.PI / 2);
      const mat = new THREE.ShaderMaterial({
        vertexShader: MARKER_VERT,
        fragmentShader: MARKER_FRAG,
        uniforms: { uColor: { value: new THREE.Color() }, uAlpha: { value: 1 }, uDash: { value: 0 }, uTime: { value: 0 } },
        transparent: true,
        depthWrite: false,
        blending: THREE.AdditiveBlending,
      });
      const mesh = new THREE.Mesh(geo, mat);
      mesh.rotation.x = -Math.PI / 2;
      mesh.visible = false;
      this.scene.add(mesh);
      this.markers.push({ mesh, mat });
    }

    // --- particles & routes -----------------------------------------
    this.comets = new PointsPool(8000, this.shared);
    this.swarm = new PointsPool(3600, this.shared);
    this.dust = new PointsPool(700, this.shared);
    this.routes = new LinePool(9000, this.shared);
    this.scene.add(this.routes.object, this.comets.object, this.swarm.object, this.dust.object);
    this.swarmSeeds = seeds(3600, 6, 11);
    this.dustSeeds = seeds(700, 6, 23);

    // --- post --------------------------------------------------------
    const rt = new THREE.WebGLRenderTarget(4, 4, { type: THREE.HalfFloatType, samples: 4 });
    this.composer = new EffectComposer(this.renderer, rt);
    this.composer.addPass(new RenderPass(this.scene, this.camera));
    this.bloom = new UnrealBloomPass(new THREE.Vector2(4, 4), 0.9, 0.55, 0.18);
    this.composer.addPass(this.bloom);
    this.finish = new ShaderPass(FinishShader);
    this.composer.addPass(this.finish);
    this.composer.addPass(new OutputPass());

    this.labels = new LabelLayer(canvas.parentElement ?? document.body);
    this.applyTheme();
    this.applySettings();

    this.ro = new ResizeObserver(() => this.resize());
    this.ro.observe(canvas);
    this.bindInput();
    const onVis = () => (document.hidden ? this.pause() : this.start());
    document.addEventListener('visibilitychange', onVis);
    this.offs.push(() => document.removeEventListener('visibilitychange', onVis));
    this.resize();
    this.rig.snap(0, 0, 60, 0.2, 0.3);
  }

  /* ================================================================ */
  /* StageRenderer API                                                  */
  /* ================================================================ */

  start() {
    if (this.running || document.hidden) return;
    this.running = true;
    this.last = performance.now();
    this.raf = requestAnimationFrame(this.frame);
  }

  pause() {
    this.running = false;
    cancelAnimationFrame(this.raf);
  }

  dispose() {
    this.pause();
    this.ro.disconnect();
    this.offs.forEach((f) => f());
    this.labels.dispose();
    this.comets.dispose();
    this.swarm.dispose();
    this.dust.dispose();
    this.routes.dispose();
    this.cellGeo.dispose();
    this.cellMat.dispose();
    this.groundMat.dispose();
    this.glyphTex.dispose();
    this.fieldTex.dispose();
    this.beaconMats.forEach((m) => m.dispose());
    this.markers.forEach((m) => (m.mesh.geometry.dispose(), m.mat.dispose()));
    this.composer.dispose();
    this.renderer.dispose();
  }

  setSettings(next: VisualSettings) {
    const prev = this.s;
    this.s = next;
    if (prev.theme !== next.theme) {
      this.tc = themeColors(PALETTES[next.theme]);
      this.applyTheme();
    }
    if (prev.maxDpr !== next.maxDpr || prev.quality !== next.quality) {
      if (next.quality === 'high') this.quality = 2;
      if (next.quality === 'low') this.quality = 0;
      this.resize();
    }
    if (next.director && !prev.director) this.nextShot = this.clock + 0.5;
    this.applySettings();
  }

  setInsets(i: Insets) {
    const o = this.insets;
    if (o.left === i.left && o.right === i.right && o.top === i.top && o.bottom === i.bottom) return;
    this.insets = { ...i };
    this.resize();
  }

  setSelected(id: string | null) {
    this.selected = id;
    if (id) this.focusAgent(id);
    else this.nextShot = this.clock + 2.5;
  }

  setHighlight(id: string | null) {
    this.highlighted = id;
  }

  focusAgent(id: string, depth = Math.max(2, this.s.directorDepth)) {
    const slot = this.layout.agentSlot.get(id);
    if (!slot) return;
    const dist = Math.min(this.rig.dist.x, this.fitDist / (depth * 1.5));
    this.rig.aim(slot.x, slot.y, Math.max(5, dist), this.rig.az.x, 0.98, 2.4);
    this.lastFocus = id;
    this.lastShotAt = this.clock;
  }

  fit() {
    this.rig.aim(this.centre.x, this.centre.z, this.fitDist, this.rig.az.x, 0.88, 2.2);
    this.manualUntil = this.clock + 6;
    this.shotKind = 'wide';
  }

  zoomBy(f: number) {
    this.rig.omega = 6;
    this.rig.zoomTo(this.rig.dist.t / f);
    this.markManual();
  }

  ingest(e: HiveEvent) {
    switch (e.type) {
      case 'cluster.snapshot':
        this.intro = true;
        this.agentsRef = null;
        this.flights = [];
        this.links.clear();
        this.voting.clear();
        break;
      case 'message.sent':
        this.spawnFlight(e.data.id, e.data.from, e.data.to, e.data.kind, e.data.bytes ?? 1000);
        break;
      case 'task.assigned':
        this.bump(e.data.agentId, 0.6);
        break;
      case 'task.completed': {
        const t = this.getHive().tasks[e.data.id];
        if (!t) break;
        if (!t.parentId) {
          const orc = this.orchestratorSlot();
          if (orc) {
            this.wave(orc.x, orc.y, this.tc.ok, 1.1, 9, 0.7, 0.5);
            this.wave(orc.x, orc.y, this.tc.ok, 0.6, 6, 0.4, 0.2);
          }
          this.beaconPulse = 0;
          this.celebrate = 1;
        } else if (t.assignee) {
          const slot = this.layout.agentSlot.get(t.assignee);
          if (slot) {
            this.wave(slot.x, slot.y, this.tc.ok, 0.9, 2.6, 0.22, 0, 0.9);
            this.field.deposit(slot.x, slot.y, 1.0);
          }
          this.flash(t.assignee, this.tc.ok, 0.9);
          this.bump(t.assignee, 1);
        }
        break;
      }
      case 'task.failed': {
        const t = this.getHive().tasks[e.data.id];
        const id = t?.parentId ? t.assignee : null;
        if (!id) break;
        const slot = this.layout.agentSlot.get(id);
        if (slot) {
          this.wave(slot.x, slot.y, this.tc.fail, 1.2, 2.8, 0.28, 0, 1.2);
          this.field.deposit(slot.x, slot.y, 2.4, true);
        }
        const a = this.anims.get(id);
        if (a && !this.reducedMotion) a.shake = 1;
        this.flash(id, this.tc.fail, 1);
        this.bump(id, 3);
        this.urgent(id);
        break;
      }
      case 'consensus.opened':
        for (const p of e.data.participants) {
          this.voting.set(p, e.data.id);
          this.bump(p, 1.5);
        }
        break;
      case 'consensus.vote':
        this.flash(e.data.agentId, e.data.vote === 'reject' ? this.tc.fail : this.tc.vote, 0.9);
        break;
      case 'consensus.closed': {
        for (const [agent, cid] of this.voting) if (cid === e.data.id) this.voting.delete(agent);
        const orc = this.orchestratorSlot();
        if (orc) this.wave(orc.x, orc.y, e.data.outcome === 'approved' ? this.tc.vote : this.tc.fail, 0.9, 8, 0.6, 0.3);
        break;
      }
      case 'agent.state':
        if (e.data.state === 'blocked') this.flash(e.data.id, this.tc.fail, 0.6);
        break;
      default:
        break;
    }
  }

  /* ================================================================ */
  /* Theme / settings                                                   */
  /* ================================================================ */

  private applyTheme() {
    const tc = this.tc;
    const day = tc.pal.name === 'day' ? 1 : 0;
    this.scene.background = tc.bg;
    const u = this.cellMat.uniforms;
    u.uDay.value = day;
    (u.uFail.value as THREE.Color).copy(tc.fail);
    (u.uSelect.value as THREE.Color).copy(tc.select);
    (u.uSpare.value as THREE.Color).copy(tc.spare);
    (u.uFogColor.value as THREE.Color).copy(tc.bg);
    const g = this.groundMat.uniforms;
    g.uDay.value = day;
    (g.uGrid.value as THREE.Color).copy(tc.grid);
    (g.uPool.value as THREE.Color).copy(tc.pool);
    (g.uFogColor.value as THREE.Color).copy(tc.bg);
    for (const m of this.beaconMats) {
      (m.uniforms.uColor.value as THREE.Color).copy(tc.caste.orchestrator);
      m.blending = day ? THREE.NormalBlending : THREE.AdditiveBlending;
      m.needsUpdate = true;
    }
    for (const mk of this.markers) {
      mk.mat.blending = day ? THREE.NormalBlending : THREE.AdditiveBlending;
      mk.mat.needsUpdate = true;
    }
    for (const p of [this.comets, this.swarm, this.dust]) p.setBlending(!day);
    this.routes.setBlending(!day);
    this.renderer.toneMapping = day ? THREE.NoToneMapping : THREE.ACESFilmicToneMapping;
    this.renderer.toneMappingExposure = day ? 1 : 1.05;
    this.finish.uniforms.uVigColor.value = tc.vignette.toArray();
  }

  private applySettings() {
    const s = this.s;
    const day = this.tc.pal.name === 'day';
    this.cellMat.uniforms.uGlowMul.value = 0.35 + 0.65 * s.cellGlow;
    this.groundMat.uniforms.uGridAlpha.value = s.lattice * (day ? 0.32 : 0.28);
    this.groundMat.uniforms.uFieldStrength.value = s.fieldStrength;
    this.bloom.strength = s.bloom * (day ? 0.1 : 0.85);
    this.bloom.enabled = this.bloom.strength > 0.01 && this.quality > 0;
    this.finish.uniforms.uVignette.value = s.vignette * (day ? 0.5 : 0.85);
    this.finish.uniforms.uGrain.value = this.quality > 0 ? s.grain : 0;
  }

  /* ================================================================ */
  /* Frame                                                              */
  /* ================================================================ */

  private frame = (now: number) => {
    if (!this.running) return;
    this.raf = requestAnimationFrame(this.frame);
    const rdt = Math.min(0.05, Math.max(0.001, (now - this.last) / 1000));
    this.last = now;
    this.clock += rdt;
    const dt = rdt * this.s.animSpeed;
    this.time += dt;
    this.frameN++;

    this.syncHive();
    this.updateDirector(rdt);
    this.rig.update(rdt);
    this.rig.apply(this.camera);
    this.updateAgents(dt);
    this.updateWaves(dt);
    this.updateCells(dt);
    this.updateFlights(dt);
    this.updateSwarm();
    this.updateDust();
    this.updateBeacon(dt);
    this.updateMarkers();
    const every = this.quality === 2 ? 1 : 2;
    if (this.frameN % every === 0) {
      this.field.step(dt * every, this.s.fieldPersistence, this.s.fieldSpread);
      this.field.render(this.tc.pal, 1);
      this.fieldTex.needsUpdate = true;
    }
    this.updateLabels();
    this.cellMat.uniforms.uTime.value = this.time;
    this.finish.uniforms.uTime.value = this.time;
    this.composer.render(rdt);
    this.trackPerf(rdt);
  };

  private ensureSlotCapacity(required: number) {
    if (required <= this.slotH.length) return;
    if (required > MAX_COMB_SLOTS) throw new RangeError('蜂巢布局超出协议视图窗口');
    const capacity = Math.min(MAX_COMB_SLOTS, Math.max(required, this.slotH.length * 2));
    const grow = (previous: Float32Array) => {
      const next = new Float32Array(capacity);
      next.set(previous);
      return next;
    };
    this.slotH = grow(this.slotH);
    this.slotV = grow(this.slotV);
    this.slotBorn = grow(this.slotBorn);
    // Dispose old GPU buffers before replacing attributes; the same geometry is
    // uploaded again next frame. Existing slot indexes and animation values stay.
    this.cellGeo.dispose();
    const resize = (name: string, previous: THREE.InstancedBufferAttribute) => {
      const values = new Float32Array(capacity * previous.itemSize);
      values.set(previous.array);
      const next = new THREE.InstancedBufferAttribute(values, previous.itemSize);
      next.setUsage(THREE.DynamicDrawUsage);
      this.cellGeo.setAttribute(name, next);
      return next;
    };
    this.iPos = resize('iPos', this.iPos);
    this.iDim = resize('iDim', this.iDim);
    this.iColor = resize('iColor', this.iColor);
    this.iA = resize('iA', this.iA);
    this.iB = resize('iB', this.iB);
    this.iFlash = resize('iFlash', this.iFlash);
  }

  private syncHive() {
    const hive = this.getHive();
    this.hive = hive;
    if (hive.agents === this.agentsRef) return;
    this.agentsRef = hive.agents;
    const { added, removed } = this.layout.sync(hive.agents, hive.agentOrder);
    // register any new slots (layout.all is append-only)
    const all = this.layout.all;
    this.ensureSlotCapacity(all.length);
    for (let i = this.slotIndex.size; i < all.length; i++) {
      this.slotIndex.set(all[i].key, i);
      this.slotBorn[i] = this.time + 0.2 + all[i].ring * 0.13 + Math.random() * 0.1;
      this.slotH[i] = -0.05;
    }
    for (const id of added) {
      this.anims.set(id, {
        glow: 0,
        fill: 0,
        act: 0,
        flash: 0,
        flashColor: new THREE.Color(),
        lastFlash: -1,
        shake: 0,
        activity: 0,
      });
      const slot = this.layout.agentSlot.get(id)!;
      const i = this.slotIndex.get(slot.key)!;
      this.slotBorn[i] = this.intro ? this.time + 0.4 + slot.ring * 0.16 + (hash(id) % 9) * 0.02 : this.time;
    }
    for (const r of removed) {
      this.anims.delete(r.id);
      if (this.selected === r.id) this.hooks.onSelect?.(null);
    }
    if (added.length || removed.length) {
      const b = this.layout.bounds;
      this.centre.set((b.minX + b.maxX) / 2, 0, (b.minY + b.maxY) / 2);
      this.radius = Math.max(b.maxX - b.minX, b.maxY - b.minY) / 2;
      this.computeFit();
      const g = this.groundMat.uniforms;
      (g.uCenter.value as THREE.Vector3).copy(this.centre);
      g.uRadius.value = this.radius;
      const rad = this.radius + 4;
      const cover = `${this.centre.x.toFixed(1)},${this.centre.z.toFixed(1)},${rad.toFixed(1)}`;
      if (cover !== this.fieldCover) {
        this.fieldCover = cover;
        this.field.cover(this.centre.x, this.centre.z, rad);
        (g.uFieldRect.value as THREE.Vector4).set(this.centre.x - rad, this.centre.z - rad, rad * 2, 0);
      }
      if (this.intro && added.length) {
        // establishing move: from high above, swoop down into the colony
        this.rig.snap(this.centre.x, this.centre.z, this.fitDist * 2.1, 0.15, 0.22);
        this.rig.aim(this.centre.x, this.centre.z, this.fitDist * 0.98, 0.72, 0.9, this.reducedMotion ? 6 : 0.75);
        this.nextShot = this.clock + 7;
        this.manualUntil = 0;
        this.beaconLevel = 0;
        this.intro = false;
      }
    }
  }

  private computeFit() {
    const availW = Math.max(200, this.W - this.insets.left - this.insets.right);
    const availH = Math.max(200, this.H - this.insets.top - this.insets.bottom);
    const t = Math.tan(THREE.MathUtils.degToRad(this.camera.fov) / 2);
    const halfV = Math.atan((t * availH) / this.H);
    const halfH = Math.atan((t * availW) / this.H);
    const R = this.radius + 1.6;
    this.fitDist = Math.min(R / Math.sin(Math.min(halfV * 1.18, halfH)), CameraRig.DIST_MAX);
    // haze scales with the colony so depth reads the same at any size
    this.shared.uFogDensity.value = 1 / (this.fitDist * 2.6);
  }

  private resize() {
    const rect = this.canvas.getBoundingClientRect();
    if (rect.width < 2 || rect.height < 2) return;
    this.W = rect.width;
    this.H = rect.height;
    const scale = this.quality === 2 ? 1 : this.quality === 1 ? 0.8 : 0.6;
    this.dpr = Math.min(window.devicePixelRatio || 1, this.s.maxDpr) * scale;
    this.renderer.setPixelRatio(this.dpr);
    this.renderer.setSize(this.W, this.H, false);
    this.composer.setPixelRatio(this.dpr);
    this.composer.setSize(this.W, this.H);
    this.camera.aspect = this.W / this.H;
    const i = this.insets;
    this.camera.setViewOffset(this.W, this.H, (i.right - i.left) / 2, (i.bottom - i.top) / 2, this.W, this.H);
    this.camera.updateProjectionMatrix();
    this.shared.uScale.value = (this.H * this.dpr) / (2 * Math.tan(THREE.MathUtils.degToRad(this.camera.fov) / 2));
    const availW = this.W - i.left - i.right;
    const availH = this.H - i.top - i.bottom;
    this.finish.uniforms.uCenter.value = [(i.left + availW / 2) / this.W, 1 - (i.top + availH / 2) / this.H];
    this.computeFit();
    this.applySettings();
  }

  /* ================================================================ */
  /* Director                                                           */
  /* ================================================================ */

  private updateDirector(rdt: number) {
    const decay = Math.exp(-rdt / 6);
    for (const a of this.anims.values()) a.activity *= decay;
    const manual = this.clock < this.manualUntil;
    if (this.selected) {
      const slot = this.layout.agentSlot.get(this.selected);
      if (slot && !manual) {
        this.rig.tx.t = slot.x;
        this.rig.tz.t = slot.y;
      }
      return;
    }
    if (!this.s.director || this.reducedMotion || manual) return;
    // slow orbital drift keeps the scene alive between cuts
    this.rig.az.t += this.s.orbit * 0.055 * rdt;
    if (this.clock < this.nextShot || this.clock < this.hoverHoldUntil) return;
    this.pickShot();
  }

  private pickShot() {
    const pace = this.s.directorPace;
    this.nextShot = this.clock + pace * (0.8 + Math.random() * 0.45);
    this.lastShotAt = this.clock;
    if (!this.anims.size) return;
    const az = this.rig.az.x;
    const roll = Math.random();
    const wideOk = this.shotKind !== 'wide' && this.shotKind !== 'top';
    if (wideOk && roll < 0.22) {
      this.shotKind = 'wide';
      this.rig.aim(this.centre.x, this.centre.z, this.fitDist * (0.92 + Math.random() * 0.12), az + (Math.random() - 0.5) * 1.4, 0.82 + Math.random() * 0.12, 0.85);
      return;
    }
    if (wideOk && roll < 0.3) {
      this.shotKind = 'top';
      this.rig.aim(this.centre.x, this.centre.z, this.fitDist * 1.02, az + 0.3, 0.2, 0.8);
      return;
    }
    let best: string | null = null;
    let score = -1;
    for (const [id, a] of this.anims) {
      if (id === this.lastFocus) continue;
      const sc = a.activity + Math.random() * 0.5;
      if (sc > score) {
        score = sc;
        best = id;
      }
    }
    const slot = best ? this.layout.agentSlot.get(best) : undefined;
    const agent = best ? this.hive.agents[best] : undefined;
    if (!best || !slot || !agent) return;
    this.lastFocus = best;
    const depth = this.s.directorDepth;
    if (roll < 0.5 && agent.caste !== 'orchestrator') {
      const c = this.layout.districtCentre(agent.caste);
      if (c) {
        this.shotKind = 'district';
        this.rig.aim(c.x, c.y, this.fitDist / (depth * 0.85), az + (Math.random() - 0.5) * 1.2, 1.02, 0.8);
        return;
      }
    }
    if (roll < 0.62) {
      // low, sweeping angle across the comb
      this.shotKind = 'low';
      this.rig.aim(slot.x, slot.y, this.fitDist / (depth * 1.05), az + (Math.random() < 0.5 ? -1 : 1) * (0.6 + Math.random() * 0.6), 1.22, 0.7);
      return;
    }
    this.shotKind = 'focus';
    this.rig.aim(slot.x, slot.y, this.fitDist / (depth * 1.55), az + (Math.random() - 0.5) * 1.6, 0.95 + Math.random() * 0.2, 0.9);
  }

  private urgent(id: string) {
    if (!this.s.director || this.reducedMotion || this.selected || this.clock < this.manualUntil) return;
    if (this.clock - this.lastShotAt < 3.5) return;
    const slot = this.layout.agentSlot.get(id);
    if (!slot) return;
    this.shotKind = 'focus';
    this.lastFocus = id;
    this.lastShotAt = this.clock;
    this.nextShot = this.clock + Math.max(5, this.s.directorPace * 0.8);
    this.rig.aim(slot.x, slot.y, this.fitDist / (this.s.directorDepth * 1.4), this.rig.az.x, 1.0, 1.3);
  }

  private markManual() {
    this.manualUntil = this.clock + 12;
    this.nextShot = Math.max(this.nextShot, this.manualUntil);
    this.hooks.onManual?.();
  }

  /* ================================================================ */
  /* Visual state                                                       */
  /* ================================================================ */

  private bump(id: string, amount: number) {
    const a = this.anims.get(id);
    if (a) a.activity += amount;
  }

  /** Photosensitivity guard: one flash per cell per 0.4 s (1.2 s with reduced motion). */
  private flash(id: string, color: THREE.Color, amount: number) {
    const a = this.anims.get(id);
    if (!a) return;
    const gap = this.reducedMotion ? 1.2 : 0.4;
    if (this.time - a.lastFlash < gap) return;
    a.lastFlash = this.time;
    a.flash = Math.max(a.flash, amount * (this.reducedMotion ? 0.4 : 1));
    a.flashColor.copy(color);
  }

  private wave(x: number, z: number, color: THREE.Color, strength: number, speed: number, width: number, delay = 0, life?: number) {
    const reach = this.radius * 1.6 + 6;
    this.waves.push({
      x,
      z,
      t: -delay,
      speed,
      life: life ?? reach / speed,
      width,
      strength: this.reducedMotion ? strength * 0.35 : strength,
      color: color.clone(),
      cellBoost: life ? 0 : 1,
    });
    if (this.waves.length > MAX_WAVES) this.waves.shift();
  }

  private orchestratorSlot(): Slot | null {
    for (const [id, slot] of this.layout.agentSlot) if (this.hive.agents[id]?.caste === 'orchestrator') return slot;
    return null;
  }

  private cellTop(slot: Slot) {
    const i = this.slotIndex.get(slot.key);
    return i === undefined ? 0.3 : Math.max(0.05, this.slotH[i]);
  }

  private spawnFlight(id: string, from: string, to: string, kind: MessageKind, bytes: number) {
    const src = this.layout.agentSlot.get(from);
    if (!src) return;
    if (to === '*') {
      if (kind === 'heartbeat') {
        if (!this.s.heartbeatWave) return;
        this.beaconPulse = 0;
        this.wave(src.x, src.y, this.tc.caste.orchestrator, 0.42, 7.5, 0.5, 0.55);
      } else {
        this.beaconPulse = 0;
        this.wave(src.x, src.y, this.tc.message[kind], 0.75, 8.5, 0.55, 0.4);
      }
      return;
    }
    const dst = this.layout.agentSlot.get(to);
    if (!dst || dst === src) return;
    const dist = Math.hypot(dst.x - src.x, dst.y - src.y);
    const cap = this.quality === 0 ? 100 : 260;
    if (this.flights.length >= cap) this.flights.shift();
    const h = hash(id);
    this.flights.push({
      from,
      to,
      t: 0,
      dur: (0.55 + dist * 0.05) / this.s.flightSpeed,
      color: this.tc.message[kind],
      weight: 0.75 + Math.min(1, bytes / 8000) * 0.6,
      arrived: false,
      kind,
      lift: 0.7 + dist * 0.22 + ((h % 100) / 100) * 0.6,
    });
    const key = from < to ? `${from}|${to}` : `${to}|${from}`;
    const link = this.links.get(key);
    if (link) {
      link.heat = Math.min(4, link.heat + 1);
      link.color = this.tc.message[kind];
    } else if (this.links.size < 220) this.links.set(key, { a: from, b: to, heat: 1, color: this.tc.message[kind] });
    this.bump(from, 0.3);
    this.bump(to, 0.2);
  }

  private updateAgents(dt: number) {
    const hive = this.hive;
    const k = 1 - Math.exp(-dt * 4);
    for (const [id, a] of this.anims) {
      const ag = hive.agents[id];
      if (!ag) continue;
      a.glow += (GLOW[ag.state] - a.glow) * k;
      a.act += (ACT[ag.state] - a.act) * (1 - Math.exp(-dt * 2.2));
      a.flash *= Math.exp(-dt * 3.4);
      a.shake *= Math.exp(-dt * 4.5);
      const task = ag.taskId ? hive.tasks[ag.taskId] : undefined;
      const working = ag.state === 'acting' || ag.state === 'waiting' || ag.state === 'thinking';
      const target = task && working ? task.progress : 0;
      if (target < a.fill - 0.3) a.fill += (target - a.fill) * (1 - Math.exp(-dt * 5));
      else a.fill += (target - a.fill) * (1 - Math.exp(-dt * 3));
      const slot = this.layout.agentSlot.get(id);
      if (!slot) continue;
      if (ag.state === 'acting') this.field.deposit(slot.x, slot.y, 0.7 * dt);
      else if (ag.state === 'thinking') this.field.deposit(slot.x, slot.y, 0.28 * dt);
      else if (ag.state === 'blocked') this.field.deposit(slot.x, slot.y, 0.8 * dt, true);
    }
    this.celebrate *= Math.exp(-dt * 1.4);
  }

  private updateWaves(dt: number) {
    for (const w of this.waves) w.t += dt;
    this.waves = this.waves.filter((w) => w.t < w.life + 0.5);
    const g = this.groundMat.uniforms;
    const W = g.uWaves.value as THREE.Vector4[];
    const C = g.uWaveCol.value as THREE.Vector4[];
    let n = 0;
    for (const w of this.waves) {
      if (w.t < 0 || n >= MAX_WAVES) continue;
      const fade = clamp01(1 - w.t / (w.life + 0.5));
      W[n].set(w.x, w.z, w.t * w.speed, w.strength * fade * fade);
      C[n].set(w.color.r, w.color.g, w.color.b, w.width);
      n++;
    }
    g.uWaveCount.value = n;
  }

  private waveBoost(x: number, z: number) {
    let b = 0;
    for (const w of this.waves) {
      if (w.t < 0 || !w.cellBoost) continue;
      const d = Math.hypot(x - w.x, z - w.z);
      const off = (d - w.t * w.speed) / 1.2;
      b += w.strength * Math.exp(-off * off) * clamp01(1 - w.t / (w.life + 0.5));
    }
    return b;
  }

  private updateCells(dt: number) {
    const hive = this.hive;
    const s = this.s;
    const all = this.layout.all;
    const maxRing = this.layout.maxRing;
    const spareRings = s.showSpare ? 5 : 0;
    const P = this.iPos.array as Float32Array;
    const D = this.iDim.array as Float32Array;
    const C = this.iColor.array as Float32Array;
    const A = this.iA.array as Float32Array;
    const B = this.iB.array as Float32Array;
    const F = this.iFlash.array as Float32Array;
    const radius = 1 - Math.max(0.03, s.cellGap);
    const w = 9;
    const zeta = 0.42;
    let n = 0;
    for (let si = 0; si < all.length; si++) {
      const slot = all[si];
      const id = slot.agentId;
      const agent = id ? hive.agents[id] : undefined;
      const a = id ? this.anims.get(id) : undefined;
      const born = this.time >= this.slotBorn[si];
      const boost = this.waveBoost(slot.x, slot.y);
      let target: number;
      if (agent && a) {
        target =
          agent.caste === 'orchestrator'
            ? ORC_HEIGHT + 0.12 * Math.sin(this.time * 1.3)
            : HEIGHT[agent.state] + (agent.state === 'acting' ? agent.load * 0.6 : 0);
        target += boost * 0.32;
      } else {
        if (slot.ring > maxRing + spareRings) {
          this.slotH[si] = -0.05;
          continue;
        }
        target = SPARE_HEIGHT + boost * 0.08;
      }
      if (!born) target = -0.05;
      // springy rise and settle
      const x = this.slotH[si];
      let v = this.slotV[si];
      v += (w * w * (target - x) - 2 * zeta * w * v) * dt;
      this.slotV[si] = v;
      this.slotH[si] = x + v * dt;
      const h = this.slotH[si];
      if (h <= 0.002) continue;

      const o = n * 3;
      const shake = a && a.shake > 0.01 ? Math.sin(this.time * 58) * a.shake * 0.07 : 0;
      P[o] = slot.x + shake;
      P[o + 1] = 0;
      P[o + 2] = slot.y;
      D[n * 2] = radius;
      D[n * 2 + 1] = h;
      const q = n * 4;
      if (agent && a) {
        const col = this.tc.caste[agent.caste];
        C[o] = col.r;
        C[o + 1] = col.g;
        C[o + 2] = col.b;
        let glow = a.glow;
        if (agent.state === 'thinking' && !this.reducedMotion) glow *= 0.72 + 0.28 * Math.sin(this.time * 3.1 + (hash(agent.id) % 628) / 100);
        const orc = agent.caste === 'orchestrator';
        A[q] = Math.min(1.6, (orc ? Math.max(0.55, glow) : glow) + boost * 0.8 + this.celebrate * 0.25);
        // the orchestrator carries a permanent, breathing core of light
        A[q + 1] = orc ? 0.58 + 0.06 * Math.sin(this.time * 1.6) : s.honeyFill ? clamp01(a.fill) : 0;
        A[q + 2] = a.flash;
        A[q + 3] = agent.caste === 'orchestrator' ? 2 : 1;
        B[q] = id === this.selected ? 1 : id === this.hover || id === this.highlighted ? 0.55 : 0;
        B[q + 1] = agent.state === 'blocked' ? 1 : 0;
        B[q + 2] = agent.state === 'paused' || agent.state === 'offline' ? 1 : 0;
        B[q + 3] = CASTE_INDEX[agent.caste];
        F[o] = a.flashColor.r;
        F[o + 1] = a.flashColor.g;
        F[o + 2] = a.flashColor.b;
      } else {
        const fade = clamp01(1 - (slot.ring - maxRing - 0.5) / (spareRings + 0.5)) * 0.85;
        C[o] = C[o + 1] = C[o + 2] = 0;
        A[q] = fade;
        A[q + 1] = 0;
        A[q + 2] = 0;
        A[q + 3] = 0;
        B[q] = 0;
        B[q + 1] = 0;
        B[q + 2] = 0;
        B[q + 3] = -1;
        F[o] = F[o + 1] = F[o + 2] = 0;
      }
      n++;
    }
    this.cellGeo.instanceCount = n;
    for (const attr of [this.iPos, this.iDim, this.iColor, this.iA, this.iB, this.iFlash]) {
      attr.clearUpdateRanges();
      attr.addUpdateRange(0, n * attr.itemSize);
      attr.needsUpdate = true;
    }
  }

  private arcPoint(ax: number, ay: number, az: number, bx: number, by: number, bz: number, lift: number, t: number, out: THREE.Vector3) {
    const u = 1 - t;
    const cx = (ax + bx) / 2;
    const cz = (az + bz) / 2;
    const cy = Math.max(ay, by) + lift * 2;
    out.set(u * u * ax + 2 * u * t * cx + t * t * bx, u * u * ay + 2 * u * t * cy + t * t * by, u * u * az + 2 * u * t * cz + t * t * bz);
    return out;
  }

  private updateFlights(dt: number) {
    const s = this.s;
    const trail = s.trailLength;
    const glow = s.messageGlow;
    const day = this.tc.pal.name === 'day';
    const N = this.quality === 2 ? 26 : this.quality === 1 ? 16 : 9;
    const p = this.tmpV;
    this.comets.begin();
    const keep: Flight[] = [];
    for (const f of this.flights) {
      const A = this.layout.agentSlot.get(f.from);
      const B = this.layout.agentSlot.get(f.to);
      if (!A || !B) continue;
      f.t += dt / f.dur;
      const ay = this.cellTop(A) + 0.08;
      const by = this.cellTop(B) + 0.08;
      if (f.t >= 1 && !f.arrived) {
        f.arrived = true;
        this.flash(f.to, f.color, f.kind === 'report' ? 0.55 : 0.4);
        this.field.deposit(B.x, B.y, 0.4 * f.weight);
      }
      if (f.t > 1 + trail) continue;
      keep.push(f);
      const head = Math.min(1, f.t);
      const tail = Math.max(0, f.t - trail);
      const fade = f.t > 1 ? 1 - (f.t - 1) / trail : 1;
      const c = f.color;
      for (let i = 0; i <= N; i++) {
        const u = tail + ((head - tail) * i) / N;
        this.arcPoint(A.x, ay, A.y, B.x, by, B.y, f.lift, u, p);
        const k = i / N;
        if (f.t < 1 && i % 3 === 0) this.field.deposit(p.x, p.z, 0.25 * dt * f.weight);
        this.comets.push(p.x, p.y, p.z, c.r * 1.4, c.g * 1.4, c.b * 1.4, Math.pow(k, 1.6) * fade * (day ? 0.9 : 1), (0.07 + 0.2 * k) * f.weight);
      }
      if (f.t < 1 && glow > 0) {
        this.arcPoint(A.x, ay, A.y, B.x, by, B.y, f.lift, head, p);
        this.comets.push(p.x, p.y, p.z, c.r * 1.6, c.g * 1.6, c.b * 1.6, (day ? 0.35 : 0.6) * glow, 1.05 * f.weight * (0.7 + 0.3 * glow));
        if (!day) this.comets.push(p.x, p.y, p.z, 2.2, 2.0, 1.7, 1, 0.22 * f.weight);
      }
    }
    this.flights = keep;
    this.comets.end();

    // persistent routes: who has been talking to whom recently
    this.routes.begin();
    const decay = Math.exp(-dt / 5);
    const SEG = 14;
    for (const [key, l] of this.links) {
      l.heat *= decay;
      if (l.heat < 0.03) {
        this.links.delete(key);
        continue;
      }
      const A = this.layout.agentSlot.get(l.a);
      const B = this.layout.agentSlot.get(l.b);
      if (!A || !B) continue;
      const dist = Math.hypot(A.x - B.x, A.y - B.y);
      const lift = 0.7 + dist * 0.22;
      const ay = this.cellTop(A) + 0.08;
      const by = this.cellTop(B) + 0.08;
      const alpha = Math.min(0.65, l.heat * 0.22) * (day ? 1.4 : 1);
      let px = A.x;
      let py = ay;
      let pz = A.y;
      for (let i = 1; i <= SEG; i++) {
        this.arcPoint(A.x, ay, A.y, B.x, by, B.y, lift, i / SEG, p);
        const mid = 1 - Math.abs(i / SEG - 0.5) * 1.2;
        this.routes.seg(px, py, pz, p.x, p.y, p.z, l.color.r, l.color.g, l.color.b, alpha * mid, alpha * mid);
        px = p.x;
        py = p.y;
        pz = p.z;
      }
    }
    this.routes.end();
  }

  private updateSwarm() {
    const total = Math.min(this.swarm.cap, Math.round(1500 * this.s.swarm * (this.quality === 0 ? 0.4 : this.quality === 1 ? 0.7 : 1)));
    const ids = this.hive.agentOrder;
    const day = this.tc.pal.name === 'day';
    this.swarm.begin();
    if (!ids.length || total <= 0) return this.swarm.end();
    const t = this.reducedMotion ? this.time * 0.25 : this.time;
    const S = this.swarmSeeds;
    for (let i = 0; i < total; i++) {
      const id = ids[i % ids.length];
      const a = this.anims.get(id);
      const slot = this.layout.agentSlot.get(id);
      const agent = this.hive.agents[id];
      if (!a || !slot || !agent) continue;
      const act = a.act;
      const s0 = S[i * 6];
      const s1 = S[i * 6 + 1];
      const s2 = S[i * 6 + 2];
      const s3 = S[i * 6 + 3];
      const s4 = S[i * 6 + 4];
      const top = this.cellTop(slot);
      const speed = 0.35 + s1 * 0.9;
      const ang = s0 * 6.2832 + t * speed * (0.25 + 2.4 * act) * (s3 > 0.5 ? 1 : -1);
      const r = (0.35 + 0.85 * s2) * (0.55 + 0.8 * act);
      const bob = Math.sin(t * (1.1 + s4 * 2.2) + s0 * 20) * (0.08 + 0.35 * act);
      const y = top + 0.12 + (0.15 + 1.4 * act * s3) + bob;
      const x = slot.x + Math.cos(ang) * r + Math.sin(t * 2.7 + s4 * 9) * 0.06 * act;
      const z = slot.y + Math.sin(ang) * r * 0.92;
      const col = agent.state === 'blocked' ? this.tc.fail : this.tc.caste[agent.caste];
      const vis = act < 0.1 ? (s4 < 0.25 ? 0.18 : 0) : 0.2 + 0.8 * act;
      const tw = 0.65 + 0.35 * Math.sin(t * 6 + s0 * 40);
      const brightness = day ? 0.85 : 1.7 + this.celebrate * 1.5;
      this.swarm.push(x, y, z, col.r * brightness, col.g * brightness, col.b * brightness, vis * tw * (day ? 0.8 : 0.9), 0.06 + 0.06 * s1);
    }
    this.swarm.end();
  }

  private updateDust() {
    const count = Math.min(this.dust.cap, Math.round(this.s.motes * (this.quality === 0 ? 0 : this.quality === 1 ? 0.6 : 1)));
    const D = this.dustSeeds;
    const t = this.reducedMotion ? 0 : this.time;
    const c = this.tc.dust;
    const R = this.radius + 18;
    this.dust.begin();
    for (let i = 0; i < count; i++) {
      const s0 = D[i * 6];
      const s1 = D[i * 6 + 1];
      const s2 = D[i * 6 + 2];
      const s3 = D[i * 6 + 3];
      const s4 = D[i * 6 + 4];
      const x = this.centre.x + (s0 - 0.5) * 2 * R + Math.sin(t * 0.07 + s3 * 30) * 1.5;
      const z = this.centre.z + (s1 - 0.5) * 2 * R + Math.cos(t * 0.05 + s4 * 30) * 1.5;
      const y = 0.4 + s2 * 11 + Math.sin(t * 0.2 + s0 * 50) * 0.4;
      this.dust.push(x, y, z, c.r, c.g, c.b, 0.12 + 0.3 * s3, 0.035 + 0.06 * s4);
    }
    this.dust.end();
  }

  private updateBeacon(dt: number) {
    const orc = this.orchestratorSlot();
    this.beacon.visible = !!orc;
    if (!orc) return;
    const i = this.slotIndex.get(orc.key);
    const born = i !== undefined && this.time >= this.slotBorn[i] + 0.4;
    this.beaconLevel += ((born ? 1 : 0) - this.beaconLevel) * (1 - Math.exp(-dt * 1.2));
    this.beaconPulse += dt;
    this.beacon.position.set(orc.x, this.cellTop(orc), orc.y);
    const day = this.tc.pal.name === 'day';
    this.beacon.children.forEach((m, k) => {
      const mat = this.beaconMats[k];
      mat.uniforms.uTime.value = this.time;
      mat.uniforms.uPulse.value = this.reducedMotion ? 9 : this.beaconPulse;
      mat.uniforms.uIntensity.value = (m.userData.intensity as number) * this.beaconLevel * (day ? 0.35 : 1) * (0.85 + this.celebrate * 0.8);
    });
  }

  private updateMarkers() {
    const want: { id: string; color: THREE.Color; alpha: number; dash: number; scale: number }[] = [];
    if (this.selected) want.push({ id: this.selected, color: this.tc.select, alpha: 0.95, dash: 0, scale: 1.12 });
    const hl = this.hover ?? this.highlighted;
    if (hl && hl !== this.selected) want.push({ id: hl, color: this.tc.select, alpha: 0.5, dash: 0, scale: 1.04 });
    for (const id of this.voting.keys()) want.push({ id, color: this.tc.vote, alpha: 0.9, dash: 9, scale: 1.2 });
    for (let k = 0; k < this.markers.length; k++) {
      const m = this.markers[k];
      const w = want[k];
      const slot = w ? this.layout.agentSlot.get(w.id) : undefined;
      if (!w || !slot) {
        m.mesh.visible = false;
        continue;
      }
      m.mesh.visible = true;
      m.mesh.position.set(slot.x, 0.012 + k * 0.001, slot.y);
      const pulse = w.dash ? 1 : 1 + 0.04 * Math.sin(this.time * 4);
      m.mesh.scale.setScalar(w.scale * pulse);
      (m.mat.uniforms.uColor.value as THREE.Color).copy(w.color);
      m.mat.uniforms.uAlpha.value = w.alpha;
      m.mat.uniforms.uDash.value = w.dash;
      m.mat.uniforms.uTime.value = this.time;
    }
  }

  private updateLabels() {
    const mode = this.s.labels;
    const specs: LabelSpec[] = [];
    const cands: { id: string; pri: number }[] = [];
    if (this.selected) cands.push({ id: this.selected, pri: 100 });
    if (this.hover) cands.push({ id: this.hover, pri: 90 });
    if (this.highlighted) cands.push({ id: this.highlighted, pri: 80 });
    if (mode !== 'off') {
      for (const [id, a] of this.anims) {
        const ag = this.hive.agents[id];
        if (!ag) continue;
        if (ag.caste === 'orchestrator') cands.push({ id, pri: 70 });
        else if (ag.state === 'blocked') cands.push({ id, pri: 60 });
        else if (mode === 'always') cands.push({ id, pri: 10 + a.activity });
        else if (a.activity > 0.8) cands.push({ id, pri: 10 + a.activity });
      }
    }
    cands.sort((a, b) => b.pri - a.pri);
    const limit = mode === 'always' ? 60 : mode === 'off' ? 3 : 7;
    const seen = new Set<string>();
    const p = this.tmpV;
    const camPos = this.camera.position;
    for (const c of cands) {
      if (specs.length >= limit || seen.has(c.id)) continue;
      seen.add(c.id);
      const slot = this.layout.agentSlot.get(c.id);
      const agent = this.hive.agents[c.id];
      if (!slot || !agent) continue;
      const top = this.cellTop(slot);
      p.set(slot.x, top + (agent.caste === 'orchestrator' ? 0.6 : 0.35), slot.y);
      const dist = p.distanceTo(camPos);
      p.project(this.camera);
      if (p.z > 1 || p.x < -1.1 || p.x > 1.1 || p.y < -1.1 || p.y > 1.1) continue;
      const emphasis = c.id === this.selected ? 'selected' : c.id === this.hover || c.id === this.highlighted ? 'hover' : 'normal';
      // skip ordinary labels when zoomed far out; they would just be clutter
      if (emphasis === 'normal' && mode !== 'always' && dist > this.fitDist * 1.05 && agent.caste !== 'orchestrator' && agent.state !== 'blocked') continue;
      specs.push({
        id: c.id,
        x: ((p.x + 1) / 2) * this.W,
        y: ((1 - p.y) / 2) * this.H,
        depth: clamp01((dist - 6) / (this.fitDist * 1.6)),
        agent,
        task: agent.taskId ? this.hive.tasks[agent.taskId] : undefined,
        rich: emphasis !== 'normal',
        emphasis,
      });
    }
    this.labels.update(specs);
  }

  private trackPerf(rdt: number) {
    this.frameEma = this.frameEma * 0.95 + rdt * 0.05;
    if (this.s.quality !== 'auto') return;
    if (this.frameEma > 1 / 36) {
      this.slowFor += rdt;
      this.fastFor = 0;
    } else if (this.frameEma < 1 / 55) {
      this.fastFor += rdt;
      this.slowFor = 0;
    }
    if (this.slowFor > 2.5 && this.quality > 0) {
      this.quality--;
      this.slowFor = 0;
      this.resize();
    } else if (this.fastFor > 10 && this.quality < 2) {
      this.quality++;
      this.fastFor = 0;
      this.resize();
    }
  }

  /* ================================================================ */
  /* Input                                                              */
  /* ================================================================ */

  private pick(px: number, py: number): string | null {
    const ndc = new THREE.Vector2((px / this.W) * 2 - 1, -((py / this.H) * 2 - 1));
    this.raycaster.setFromCamera(ndc, this.camera);
    const o = this.raycaster.ray.origin;
    const d = this.raycaster.ray.direction;
    if (d.y > -1e-4) return null;
    const maxH = ORC_HEIGHT + 0.8;
    let t = Math.max(0, (o.y - maxH) / -d.y);
    const tEnd = o.y / -d.y;
    const step = 0.045;
    for (; t <= tEnd; t += step) {
      const x = o.x + d.x * t;
      const y = o.y + d.y * t;
      const z = o.z + d.z * t;
      const h = fromPixel(x, z);
      const slot = this.layout.slotAt(h.q, h.r);
      if (!slot?.agentId) continue;
      if (y <= this.cellTop(slot)) return slot.agentId;
    }
    return null;
  }

  private bindInput() {
    const c = this.canvas;
    const pos = (e: PointerEvent | WheelEvent | MouseEvent) => {
      const r = c.getBoundingClientRect();
      return { x: e.clientX - r.left, y: e.clientY - r.top };
    };
    const down = (e: PointerEvent) => {
      c.setPointerCapture(e.pointerId);
      const p = pos(e);
      this.pointers.set(e.pointerId, p);
      this.rig.hold();
      if (this.pointers.size === 1) {
        this.drag = { x: p.x, y: p.y, moved: false, pan: e.button === 2 || e.shiftKey || e.ctrlKey };
      } else if (this.pointers.size === 2) {
        const [a, b] = [...this.pointers.values()];
        this.pinch = { d: Math.hypot(a.x - b.x, a.y - b.y), dist: this.rig.dist.x, mx: (a.x + b.x) / 2, my: (a.y + b.y) / 2 };
        this.drag = null;
      }
    };
    const panBy = (dx: number, dy: number) => {
      const k = this.rig.dist.x * 0.0017;
      const az = this.rig.az.x;
      // screen-right and screen-forward projected onto the ground
      const rx = Math.cos(az);
      const rz = -Math.sin(az);
      const fx = -Math.sin(az);
      const fz = -Math.cos(az);
      this.rig.panBy((-dx * rx + dy * fx) * k, (-dx * rz + dy * fz) * k);
    };
    const move = (e: PointerEvent) => {
      const p = pos(e);
      if (this.pointers.has(e.pointerId)) {
        const prev = this.pointers.get(e.pointerId)!;
        this.pointers.set(e.pointerId, p);
        if (this.pinch && this.pointers.size === 2) {
          const [a, b] = [...this.pointers.values()];
          const d = Math.hypot(a.x - b.x, a.y - b.y);
          this.rig.dist.set(Math.max(CameraRig.DIST_MIN, Math.min(CameraRig.DIST_MAX, this.pinch.dist * (this.pinch.d / Math.max(1, d)))));
          const mx = (a.x + b.x) / 2;
          const my = (a.y + b.y) / 2;
          panBy(mx - this.pinch.mx, my - this.pinch.my);
          this.pinch.mx = mx;
          this.pinch.my = my;
          this.markManual();
          return;
        }
        if (this.drag) {
          if (!this.drag.moved && Math.hypot(p.x - this.drag.x, p.y - this.drag.y) > 4) this.drag.moved = true;
          if (this.drag.moved) {
            const dx = p.x - prev.x;
            const dy = p.y - prev.y;
            if (this.drag.pan || e.buttons === 2) panBy(dx, dy);
            else this.rig.orbitBy(-dx * 0.0055, -dy * 0.0042);
            this.markManual();
            c.style.cursor = 'grabbing';
          }
          return;
        }
      }
      const id = this.pick(p.x, p.y);
      this.hover = id;
      this.hoverHoldUntil = this.clock + 2.5;
      c.style.cursor = id ? 'pointer' : 'grab';
      this.hooks.onHover?.(id, p.x, p.y);
    };
    const up = (e: PointerEvent) => {
      const p = pos(e);
      const was = this.drag;
      this.pointers.delete(e.pointerId);
      if (this.pointers.size < 2) this.pinch = null;
      if (was && !was.moved && this.pointers.size === 0 && e.button === 0) this.hooks.onSelect?.(this.pick(p.x, p.y));
      if (this.pointers.size === 0) this.drag = null;
      c.style.cursor = this.hover ? 'pointer' : 'grab';
    };
    const leave = () => {
      if (this.pointers.size) return;
      this.hover = null;
      this.hooks.onHover?.(null, 0, 0);
    };
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const delta = e.deltaMode === 1 ? e.deltaY * 16 : e.deltaY;
      this.rig.omega = 7;
      this.rig.zoomTo(this.rig.dist.t * Math.exp(delta * 0.0012));
      this.markManual();
    };
    const dbl = (e: MouseEvent) => {
      const p = pos(e);
      const id = this.pick(p.x, p.y);
      if (id) this.hooks.onSelect?.(id);
      else this.fit();
    };
    const ctx = (e: Event) => e.preventDefault();
    c.addEventListener('pointerdown', down);
    c.addEventListener('pointermove', move);
    c.addEventListener('pointerup', up);
    c.addEventListener('pointercancel', up);
    c.addEventListener('pointerleave', leave);
    c.addEventListener('wheel', wheel, { passive: false });
    c.addEventListener('dblclick', dbl);
    c.addEventListener('contextmenu', ctx);
    this.offs.push(() => {
      c.removeEventListener('pointerdown', down);
      c.removeEventListener('pointermove', move);
      c.removeEventListener('pointerup', up);
      c.removeEventListener('pointercancel', up);
      c.removeEventListener('pointerleave', leave);
      c.removeEventListener('wheel', wheel);
      c.removeEventListener('dblclick', dbl);
      c.removeEventListener('contextmenu', ctx);
    });
  }
}

/* ------------------------------------------------------------------ */
/* Geometry & textures                                                 */
/* ------------------------------------------------------------------ */

/** Unit hexagonal prism: circumradius 1, y from 0 to 1, pointy along ±z. Walls + lid. */
function makePrismGeometry(): THREE.InstancedBufferGeometry {
  const pos: number[] = [];
  const nor: number[] = [];
  const uv: number[] = [];
  const top: number[] = [];
  // corners: CORNERS are (cos, sin) in the 2D layout plane; layout y maps to world z
  const cs = CORNERS.map(([x, y]) => [x, y] as const);
  for (let i = 0; i < 6; i++) {
    const [x0, z0] = cs[i];
    const [x1, z1] = cs[(i + 1) % 6];
    const nx = (x0 + x1) / 2;
    const nz = (z0 + z1) / 2;
    const len = Math.hypot(nx, nz);
    // counter-clockwise seen from outside, so walls face outward
    const quad = [
      [x0, 0, z0, 0, 0],
      [x1, 1, z1, 1, 1],
      [x1, 0, z1, 1, 0],
      [x0, 0, z0, 0, 0],
      [x0, 1, z0, 0, 1],
      [x1, 1, z1, 1, 1],
    ];
    for (const [x, y, z, u, v] of quad) {
      pos.push(x, y, z);
      nor.push(nx / len, 0, nz / len);
      uv.push(u, v);
      top.push(0);
    }
  }
  for (let i = 0; i < 6; i++) {
    const [x0, z0] = cs[i];
    const [x1, z1] = cs[(i + 1) % 6];
    // wind so the lid faces +y
    for (const [x, z] of [
      [0, 0],
      [x1, z1],
      [x0, z0],
    ]) {
      pos.push(x, 1, z);
      nor.push(0, 1, 0);
      uv.push(0, 0);
      top.push(1);
    }
  }
  const g = new THREE.InstancedBufferGeometry();
  g.setAttribute('position', new THREE.Float32BufferAttribute(pos, 3));
  g.setAttribute('normal', new THREE.Float32BufferAttribute(nor, 3));
  g.setAttribute('aUV', new THREE.Float32BufferAttribute(uv, 2));
  g.setAttribute('aTop', new THREE.Float32BufferAttribute(top, 1));
  return g;
}

function makeGlyphAtlas(): THREE.CanvasTexture {
  const S = 128;
  const c = document.createElement('canvas');
  c.width = S * 6;
  c.height = S;
  const ctx = c.getContext('2d')!;
  CASTE_LIST.forEach((caste, i) => drawGlyph(ctx, caste, i * S + S / 2, S / 2, S * 0.36, '#ffffff', S * 0.075));
  const tex = new THREE.CanvasTexture(c);
  tex.minFilter = THREE.LinearMipmapLinearFilter;
  tex.anisotropy = 4;
  return tex;
}

function seeds(n: number, k: number, seed: number) {
  const r = mulberry(seed);
  const a = new Float32Array(n * k);
  for (let i = 0; i < a.length; i++) a[i] = r();
  return a;
}
