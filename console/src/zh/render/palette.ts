import type { Caste, MessageKind } from '../../protocol/schema';
import type { ThemeName } from '../state/settings';

export type RGB = readonly [number, number, number];

export const rgba = (c: RGB, a: number) => `rgba(${c[0]},${c[1]},${c[2]},${a < 0 ? 0 : a > 1 ? 1 : a})`;

export interface Palette {
  name: ThemeName;
  bg: string;
  bloom: RGB;
  bloomAlpha: number;
  cellBase: string;
  spare: RGB;
  lattice: RGB;
  text: RGB;
  textDim: RGB;
  caste: Record<Caste, RGB>;
  message: Record<MessageKind, RGB>;
  ok: RGB;
  fail: RGB;
  vote: RGB;
  select: RGB;
  mote: RGB;
  glowOp: GlobalCompositeOperation;
  glowScale: number;
  fieldOp: GlobalCompositeOperation;
  fieldWarm: RGB;
  fieldHot: RGB;
  fieldAlert: RGB;
  vignette: RGB;
}

/*
 * Colour identity: warm honey/amber on burnt-umber black, with five cool and
 * warm caste accents. Keep in sync with the CSS tokens in src/styles/tokens.css.
 */
const NIGHT_CASTE: Record<Caste, RGB> = {
  orchestrator: [255, 178, 63],
  scout: [124, 183, 255],
  forager: [255, 214, 107],
  builder: [255, 143, 77],
  guard: [196, 155, 255],
  keeper: [111, 220, 176],
};

const DAY_CASTE: Record<Caste, RGB> = {
  orchestrator: [190, 112, 0],
  scout: [34, 104, 206],
  forager: [160, 116, 0],
  builder: [200, 78, 18],
  guard: [118, 72, 206],
  keeper: [18, 134, 94],
};

export const PALETTES: Record<ThemeName, Palette> = {
  night: {
    name: 'night',
    bg: '#0b0907',
    bloom: [255, 166, 56],
    bloomAlpha: 0.1,
    cellBase: 'rgba(26,21,15,0.94)',
    spare: [255, 214, 150],
    lattice: [255, 220, 170],
    text: [246, 236, 218],
    textDim: [176, 160, 136],
    caste: NIGHT_CASTE,
    message: {
      delegate: [255, 186, 80],
      report: [255, 236, 196],
      query: [124, 183, 255],
      vote: [196, 155, 255],
      heartbeat: [255, 178, 63],
      broadcast: [196, 155, 255],
    },
    ok: [121, 226, 166],
    fail: [255, 93, 74],
    vote: [196, 155, 255],
    select: [255, 236, 196],
    mote: [255, 224, 170],
    glowOp: 'lighter',
    glowScale: 1,
    fieldOp: 'lighter',
    fieldWarm: [214, 120, 30],
    fieldHot: [255, 214, 140],
    fieldAlert: [230, 60, 40],
    vignette: [6, 4, 3],
  },
  day: {
    name: 'day',
    bg: '#f4eee2',
    bloom: [255, 196, 110],
    bloomAlpha: 0.18,
    cellBase: 'rgba(255,252,246,0.97)',
    spare: [120, 92, 50],
    lattice: [120, 92, 50],
    text: [38, 30, 20],
    textDim: [110, 96, 76],
    caste: DAY_CASTE,
    message: {
      delegate: [196, 116, 0],
      report: [120, 90, 40],
      query: [34, 104, 206],
      vote: [118, 72, 206],
      heartbeat: [196, 116, 0],
      broadcast: [118, 72, 206],
    },
    ok: [16, 146, 86],
    fail: [210, 48, 32],
    vote: [118, 72, 206],
    select: [38, 30, 20],
    mote: [170, 120, 40],
    glowOp: 'source-over',
    glowScale: 0.45,
    fieldOp: 'multiply',
    fieldWarm: [250, 214, 150],
    fieldHot: [240, 170, 70],
    fieldAlert: [250, 160, 150],
    vignette: [214, 200, 176],
  },
};
