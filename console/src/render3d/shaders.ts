/**
 * GLSL for the 3D hive. Written in GLSL ES 1.0 style; three.js upgrades it
 * for WebGL2. All colours are linear; tone mapping happens in OutputPass.
 *
 * Night theme adds light (emissive, feeds bloom). Day theme mixes ink into
 * a porcelain base instead, so the same shaders serve a projector-friendly
 * light look. `uDay` blends between the two.
 */

const HEX = /* glsl */ `
float hexD(vec2 p) {
  // pointy-top hexagon (vertices on ±z), circumradius 1; <0 inside
  p = abs(p);
  return max(p.x, p.x * 0.5 + p.y * 0.8660254) - 0.8660254;
}
`;

const FOG = /* glsl */ `
uniform vec3 uFogColor;
uniform float uFogDensity;
vec3 applyFog(vec3 c, vec3 world) {
  float d = length(world - cameraPosition);
  float f = 1.0 - exp(-pow(uFogDensity * d, 2.0));
  return mix(c, uFogColor, clamp(f, 0.0, 1.0));
}
`;

/* ------------------------------------------------------------------ */
/* Cells: instanced hexagonal prisms                                   */
/* ------------------------------------------------------------------ */

export const CELL_VERT = /* glsl */ `
attribute vec2 aUV;      // walls: (u along edge, v height) · top: unused
attribute float aTop;    // 1 on the lid
attribute vec3 iPos;     // x, base y, z
attribute vec2 iDim;     // radius, height
attribute vec3 iColor;
attribute vec4 iA;       // glow, fill, flash, kind (0 spare, 1 agent, 2 orchestrator)
attribute vec4 iB;       // ring (0..1), alert, muted, glyph index (-1 none)
attribute vec3 iFlash;
varying vec3 vWorld;
varying vec3 vNormal;
varying vec2 vUV;
varying float vTop;
varying vec3 vLocal;
varying vec3 vColor;
varying vec4 vA;
varying vec4 vB;
varying vec3 vFlash;
varying float vH;
void main() {
  vec3 p = position;
  vec3 wp = vec3(p.x * iDim.x, p.y * iDim.y, p.z * iDim.x) + iPos;
  vWorld = wp;
  vNormal = normal;
  vUV = aUV;
  vTop = aTop;
  vLocal = p;
  vColor = iColor;
  vA = iA;
  vB = iB;
  vFlash = iFlash;
  vH = iDim.y;
  gl_Position = projectionMatrix * viewMatrix * vec4(wp, 1.0);
}
`;

export const CELL_FRAG = /* glsl */ `
uniform float uTime;
uniform float uDay;
uniform float uGlowMul;
uniform vec3 uFail;
uniform vec3 uSelect;
uniform vec3 uSpare;
uniform sampler2D uGlyphs;
varying vec3 vWorld;
varying vec3 vNormal;
varying vec2 vUV;
varying float vTop;
varying vec3 vLocal;
varying vec3 vColor;
varying vec4 vA;
varying vec4 vB;
varying vec3 vFlash;
varying float vH;
${HEX}
${FOG}

vec3 shade(vec3 base, vec3 ink, float intensity) {
  // night: emissive add · day: ink mixed into porcelain
  vec3 night = base + ink * intensity;
  vec3 day = mix(base, ink * 0.85, clamp(intensity * 0.8, 0.0, 1.0));
  return mix(night, day, uDay);
}

void main() {
  float spare = 1.0 - step(0.5, vA.w);
  float fade = mix(1.0, vA.x, spare);
  float glow = vA.x * (1.0 - spare);
  float fill = vA.y;
  float flash = vA.z;
  float ring = vB.x;

  vec3 N = normalize(vNormal);
  vec3 V = normalize(cameraPosition - vWorld);
  vec3 col = mix(vColor, uFail, vB.y * 0.85);
  float lum = dot(col, vec3(0.299, 0.587, 0.114));
  col = mix(col, vec3(lum) * 0.5, vB.z);
  col = mix(col, uSpare, spare);
  float emit = mix(1.0, 0.6, uDay) * uGlowMul;

  vec3 glass = mix(vec3(0.016, 0.012, 0.009), vec3(0.83, 0.79, 0.72), uDay);
  vec3 keyDir = normalize(vec3(-0.45, 1.0, 0.35));
  float lambert = 0.42 + 0.58 * max(dot(N, keyDir), 0.0);
  float fres = pow(1.0 - clamp(dot(N, V), 0.0, 1.0), 3.0);
  float pulse = 0.8 + 0.2 * sin(uTime * 5.0);
  vec3 c;

  if (vTop > 0.5) {
    vec2 p = vLocal.xz;
    float d = hexD(p);
    float aa = fwidth(d);
    float rim = smoothstep(-0.075 - aa, -0.012, d);
    float inner = 1.0 - smoothstep(0.006, 0.006 + aa * 1.5, abs(d + 0.27));
    float gA = 0.0;
    if (vB.w >= 0.0) {
      vec2 g = p / 0.86 + 0.5;
      if (g.x > 0.0 && g.x < 1.0 && g.y > 0.0 && g.y < 1.0) {
        gA = texture2D(uGlyphs, vec2((vB.w + g.x) / 6.0, 1.0 - g.y)).a;
      }
    }
    vec3 base = glass * lambert + col * (0.015 + 0.08 * glow + 0.22 * smoothstep(0.9, 1.0, fill)) * emit * (1.0 - uDay);
    float I = rim * (0.12 + 1.6 * glow + 2.6 * flash) + inner * (0.03 + 0.45 * glow) + gA * (0.2 + 2.0 * glow) * (1.0 - spare);
    // day: printed ink needs a higher floor so districts read at rest
    I += uDay * (rim * 0.55 + gA * 0.75 + inner * 0.2) * (1.0 - spare);
    base = mix(base, mix(base, col, 0.07 + 0.12 * glow), uDay * (1.0 - spare));
    c = shade(base, col, I * emit);
    c = shade(c, vFlash, flash * rim * 1.4 * emit);
    c = shade(c, uSelect, ring * rim * 2.2 * pulse);
  } else {
    float v = vUV.y;
    float u = vUV.x;
    float hW = v * vH;
    float corner = 1.0 - smoothstep(0.012, 0.012 + fwidth(u) * 1.5, min(u, 1.0 - u));
    float topEdge = 1.0 - smoothstep(0.018, 0.018 + fwidth(hW) * 1.5, vH - hW);
    float has = step(0.002, fill);
    float level = fill * vH;
    float filled = step(hW, level) * has;
    float men = (1.0 - smoothstep(0.0, 0.03 + fwidth(hW) * 1.5, abs(hW - level))) * has;
    // smoky glass: faint body colour, brighter towards the lid, plus a soft
    // vertical sheen so walls facing the camera never read as flat black
    float sheen = 0.5 + 0.5 * sin(u * 3.14159);
    vec3 body = col * (0.018 + 0.05 * glow) * (0.4 + 0.6 * v) * (1.0 - spare);
    vec3 base = glass * lambert + (body * (0.6 + 0.4 * sheen) + fres * col * (0.08 + 0.25 * glow)) * emit * (1.0 - uDay);
    float depthGlow = 0.35 + 0.65 * clamp(hW / max(level, 0.001), 0.0, 1.0);
    vec3 honeyNight = col * (0.16 + 0.85 * glow) * depthGlow * emit;
    vec3 honeyDay = mix(base, col, 0.55 * depthGlow);
    base = mix(base, mix(honeyNight + glass * 0.3, honeyDay, uDay), filled * 0.92);
    float I = corner * (0.06 + 0.8 * glow) + topEdge * (0.16 + 1.5 * glow + 2.4 * flash) + men * (0.9 + 1.8 * glow);
    I += uDay * (topEdge * 0.5 + corner * 0.25) * (1.0 - spare);
    c = shade(base, col, I * emit);
    c = shade(c, vFlash, flash * topEdge * 1.4 * emit);
    c = shade(c, uSelect, ring * (topEdge + corner * 0.6) * 2.0 * pulse);
    c *= mix(mix(0.3, 0.75, uDay), 1.0, smoothstep(0.0, 0.28, hW));
  }
  c = mix(uFogColor, c, fade);
  gl_FragColor = vec4(applyFog(c, vWorld), 1.0);
}
`;

/* ------------------------------------------------------------------ */
/* Ground: lattice, activity trace, shockwaves                          */
/* ------------------------------------------------------------------ */

export const MAX_WAVES = 12;

export const GROUND_VERT = /* glsl */ `
varying vec3 vWorld;
void main() {
  vec4 w = modelMatrix * vec4(position, 1.0);
  vWorld = w.xyz;
  gl_Position = projectionMatrix * viewMatrix * w;
}
`;

export const GROUND_FRAG = /* glsl */ `
uniform float uDay;
uniform float uGridAlpha;
uniform float uFieldStrength;
uniform vec3 uGrid;
uniform vec3 uPool;
uniform vec3 uCenter;
uniform float uRadius;
uniform vec4 uFieldRect;
uniform sampler2D uField;
uniform vec4 uWaves[${MAX_WAVES}];
uniform vec4 uWaveCol[${MAX_WAVES}];
uniform int uWaveCount;
varying vec3 vWorld;
${HEX}
${FOG}

vec4 hexCell(vec2 uv) {
  vec2 r = vec2(1.7320508, 3.0);
  vec2 h = r * 0.5;
  vec2 a = mod(uv, r) - h;
  vec2 b = mod(uv - h, r) - h;
  return dot(a, a) < dot(b, b) ? vec4(a, uv - a) : vec4(b, uv - b);
}

void main() {
  vec2 p = vWorld.xz;
  float rc = length(p - uCenter.xz);
  vec3 c = uFogColor;
  float pool = exp(-pow(rc / (uRadius * 1.15), 2.0));
  c += uPool * pool * mix(0.07, 0.0, uDay);
  c = mix(c, c * mix(vec3(1.0), uPool, 0.08), pool * uDay);

  vec4 hc = hexCell(p);
  float d = hexD(hc.xy);
  float line = 1.0 - smoothstep(0.0, 0.012 + fwidth(d) * 1.4, abs(d));
  float near = exp(-rc / (uRadius * 1.8));
  c = mix(c, uGrid, line * uGridAlpha * near);

  vec2 fuv = (p - uFieldRect.xy) / uFieldRect.z;
  if (fuv.x > 0.0 && fuv.x < 1.0 && fuv.y > 0.0 && fuv.y < 1.0) {
    vec4 f = texture2D(uField, vec2(fuv.x, 1.0 - fuv.y));
    vec3 night = c + f.rgb * f.a * uFieldStrength * 1.6;
    vec3 day = mix(c, c * f.rgb, clamp(f.a * uFieldStrength, 0.0, 1.0));
    c = mix(night, day, uDay);
  }

  for (int i = 0; i < ${MAX_WAVES}; i++) {
    if (i >= uWaveCount) break;
    vec4 w = uWaves[i];
    vec4 wc = uWaveCol[i];
    float k = (length(p - w.xy) - w.z) / wc.a;
    float ringv = exp(-k * k) * w.w;
    c = mix(c + wc.rgb * ringv, mix(c, wc.rgb, clamp(ringv, 0.0, 0.85)), uDay);
  }
  gl_FragColor = vec4(applyFog(c, vWorld), 1.0);
}
`;

/* ------------------------------------------------------------------ */
/* Beacon: light column above the orchestrator                         */
/* ------------------------------------------------------------------ */

export const BEACON_VERT = /* glsl */ `
varying vec2 vUv;
varying vec3 vN;
varying vec3 vWorld;
void main() {
  vUv = uv;
  vec4 w = modelMatrix * vec4(position, 1.0);
  vWorld = w.xyz;
  vN = normalize(mat3(modelMatrix) * normal);
  gl_Position = projectionMatrix * viewMatrix * w;
}
`;

export const BEACON_FRAG = /* glsl */ `
uniform float uTime;
uniform vec3 uColor;
uniform float uPulse;      // seconds since last heartbeat
uniform float uIntensity;
uniform float uCore;
varying vec2 vUv;
varying vec3 vN;
varying vec3 vWorld;
void main() {
  float y = vUv.y;
  vec3 V = normalize(cameraPosition - vWorld);
  float facing = pow(abs(dot(normalize(vN), V)), 2.0);
  float fall = exp(-y * 3.2) * smoothstep(0.0, 0.02, y);
  float bands = 0.55 + 0.45 * sin(y * 46.0 - uTime * 2.6);
  float travel = 1.0 - uPulse * 1.6;
  float pulse = exp(-pow((y - travel) * 9.0, 2.0)) * step(0.0, travel + 0.2);
  float a = (fall * (0.32 * bands + uCore) + pulse * 1.8 * fall * 2.0) * facing * uIntensity;
  gl_FragColor = vec4(uColor, clamp(a, 0.0, 4.0));
}
`;

/* ------------------------------------------------------------------ */
/* Soft particles (swarm, comets, dust)                                */
/* ------------------------------------------------------------------ */

export const POINTS_VERT = /* glsl */ `
attribute vec4 aColor;
attribute float aSize;
uniform float uScale;
uniform float uFogDensity;
varying vec4 vColor;
void main() {
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  float dist = -mv.z;
  gl_PointSize = clamp(aSize * uScale / max(dist, 0.1), 0.0, 96.0);
  float fog = exp(-pow(uFogDensity * dist, 2.0));
  vColor = vec4(aColor.rgb, aColor.a * fog);
  gl_Position = projectionMatrix * mv;
}
`;

export const POINTS_FRAG = /* glsl */ `
varying vec4 vColor;
void main() {
  vec2 q = gl_PointCoord - 0.5;
  float d = length(q) * 2.0;
  if (d > 1.0) discard;
  float a = exp(-d * d * 3.5) + 0.6 * (1.0 - smoothstep(0.0, 0.28, d));
  gl_FragColor = vec4(vColor.rgb, vColor.a * a);
}
`;

/* ------------------------------------------------------------------ */
/* Lines (communication routes) and ground markers                     */
/* ------------------------------------------------------------------ */

export const LINES_VERT = /* glsl */ `
attribute vec4 aColor;
uniform float uFogDensity;
varying vec4 vColor;
void main() {
  vec4 mv = modelViewMatrix * vec4(position, 1.0);
  float fog = exp(-pow(uFogDensity * -mv.z, 2.0));
  vColor = vec4(aColor.rgb, aColor.a * fog);
  gl_Position = projectionMatrix * mv;
}
`;

export const LINES_FRAG = /* glsl */ `
varying vec4 vColor;
void main() { gl_FragColor = vColor; }
`;

export const MARKER_VERT = /* glsl */ `
varying vec2 vP;
void main() {
  vP = position.xy;
  gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0);
}
`;

export const MARKER_FRAG = /* glsl */ `
uniform vec3 uColor;
uniform float uAlpha;
uniform float uDash;     // 0 solid, >0 number of dashes
uniform float uTime;
varying vec2 vP;
void main() {
  float a = uAlpha;
  if (uDash > 0.0) {
    float ang = atan(vP.y, vP.x) / 6.2831853 + 0.5;
    a *= step(0.45, fract(ang * uDash - uTime * 0.35));
  }
  gl_FragColor = vec4(uColor, a);
}
`;

/* ------------------------------------------------------------------ */
/* Final grade: vignette, grain, edge fringing                          */
/* ------------------------------------------------------------------ */

export const FinishShader = {
  uniforms: {
    tDiffuse: { value: null },
    uTime: { value: 0 },
    uVignette: { value: 0.6 },
    uGrain: { value: 0.1 },
    uFringe: { value: 0.0015 },
    uCenter: { value: [0.5, 0.5] },
    uVigColor: { value: [0, 0, 0] },
  },
  vertexShader: /* glsl */ `
    varying vec2 vUv;
    void main() { vUv = uv; gl_Position = projectionMatrix * modelViewMatrix * vec4(position, 1.0); }
  `,
  fragmentShader: /* glsl */ `
    uniform sampler2D tDiffuse;
    uniform float uTime;
    uniform float uVignette;
    uniform float uGrain;
    uniform float uFringe;
    uniform vec2 uCenter;
    uniform vec3 uVigColor;
    varying vec2 vUv;
    float rand(vec2 co) { return fract(sin(dot(co, vec2(12.9898, 78.233))) * 43758.5453); }
    void main() {
      vec2 dir = vUv - uCenter;
      float r = length(dir);
      vec2 off = dir * uFringe * r * 4.0;
      vec4 base = texture2D(tDiffuse, vUv);
      float cr = texture2D(tDiffuse, vUv + off).r;
      float cb = texture2D(tDiffuse, vUv - off).b;
      vec3 c = vec3(cr, base.g, cb);
      float v = smoothstep(0.35, 1.05, r * 1.25);
      c = mix(c, uVigColor, v * uVignette);
      float n = rand(vUv * 1000.0 + fract(uTime * 7.13)) - 0.5;
      c += n * uGrain * 0.12;
      gl_FragColor = vec4(c, base.a);
    }
  `,
};
