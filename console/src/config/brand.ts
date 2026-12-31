/**
 * Product identity in one place. "Alveary" (an old English word for a
 * beehive) is a working codename — run a trademark clearance check in your
 * target markets before using it publicly, then rename here.
 */
export const BRAND = {
  name: 'Alveary',
  wordmark: 'ALVEARY',
  tagline: "Hive console for multi-agent clusters",
  version: '0.3.1',
} as const;

export const OFFLINE = import.meta.env.MODE === 'offline';
export const PROJECT = 'https://github.com/Zhou-Jia1/Autonomous-Hive';
export const RELEASE = PROJECT + '/releases/tag/v' + BRAND.version;
