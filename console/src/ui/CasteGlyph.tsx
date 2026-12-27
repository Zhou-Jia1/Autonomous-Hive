import type { AgentState, Caste } from '../protocol/schema';

/** SVG twin of the canvas glyphs in render/HiveRenderer.ts (drawGlyph). */
export function CasteGlyph({ caste, size = 14 }: { caste: Caste; size?: number }) {
  const g = 8;
  const hex = Array.from({ length: 6 }, (_, i) => {
    const a = (Math.PI / 180) * (60 * i - 30);
    return `${(Math.cos(a) * g).toFixed(2)},${(Math.sin(a) * g).toFixed(2)}`;
  }).join(' ');
  return (
    <svg width={size} height={size} viewBox="-10 -10 20 20" aria-hidden="true" className={`glyph c-${caste}`}>
      <g fill="none" stroke="currentColor" strokeWidth={1.8} strokeLinejoin="round" strokeLinecap="round">
        {caste === 'orchestrator' && (
          <>
            <polygon points={hex} />
            <circle r={2.6} fill="currentColor" stroke="none" />
          </>
        )}
        {caste === 'scout' && (
          <>
            <polygon points="0,-8 6,0 0,8 -6,0" />
            <circle r={1.5} fill="currentColor" stroke="none" />
          </>
        )}
        {caste === 'forager' && (
          <>
            <circle r={6.8} />
            <circle cx={2.4} cy={-2.4} r={2.1} fill="currentColor" stroke="none" />
          </>
        )}
        {caste === 'builder' && (
          <>
            <rect x={-6.4} y={-6.4} width={12.8} height={12.8} />
            <rect x={-2.4} y={-2.4} width={4.8} height={4.8} fill="currentColor" stroke="none" />
          </>
        )}
        {caste === 'guard' && <path d="M-6.4 -6 H6.4 V0 Q6.4 5.6 0 8 Q-6.4 5.6 -6.4 0 Z" />}
        {caste === 'keeper' && <path d="M-6.4 -4.8 H6.4 M-6.4 0 H6.4 M-6.4 4.8 H6.4" />}
      </g>
    </svg>
  );
}

/** Small hexagon that encodes agent state (used in lists). */
export function StateHex({ state, caste, size = 12 }: { state: AgentState; caste: Caste; size?: number }) {
  return (
    <svg width={size} height={size} viewBox="-10 -10 20 20" aria-hidden="true" className={`state-hex s-${state} c-${caste}`}>
      <polygon points="0,-9 7.8,-4.5 7.8,4.5 0,9 -7.8,4.5 -7.8,-4.5" />
    </svg>
  );
}

/** Brand mark: a cell within a cell, with the inner cell offset like a bee entering the comb. */
export function BrandMark({ size = 26 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 32 32" aria-hidden="true" className="brand-mark">
      <polygon points="16,2 28.1,9 28.1,23 16,30 3.9,23 3.9,9" fill="none" stroke="currentColor" strokeWidth={2} strokeLinejoin="round" />
      <polygon points="19,11.5 24.2,14.5 24.2,20.5 19,23.5 13.8,20.5 13.8,14.5" fill="var(--honey)" />
      <circle cx={10.5} cy={12} r={1.6} fill="currentColor" />
    </svg>
  );
}
