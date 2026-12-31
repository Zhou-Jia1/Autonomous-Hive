import type { Caste } from '../protocol/schema';

/** Synthetic demo content. Everything here is fictional placeholder text. */

export const OBJECTIVES = [
  "Audit dependency licenses in the payments monorepo",
  "Summarize last quarter’s incident postmortems",
  "Draft a migration plan for the billing service",
  "Find the root cause of p95 latency in retrieval",
  "Triage the overnight support ticket backlog",
  "Refresh the onboarding guide for new engineers",
  "Compare three caching strategies for the catalog API",
  "Prepare a regional failover runbook",
  "Cluster mobile crash reports from the last release",
  "Evaluate the summarizer against the golden set",
  "Map data-retention obligations across services",
  "Write a deprecation notice for the v1 search API",
  "Detect churn signals in trial-account telemetry",
  "Reconcile usage metering with invoice totals",
  "Benchmark embedding models on internal queries",
  "Review access policies for the analytics warehouse",
] as const;

export const TASKS: Record<Exclude<Caste, 'orchestrator'>, readonly string[]> = {
  scout: [
    "Survey prior work and internal notes",
    "Map relevant data sources",
    "Collect constraints and requirements",
    "Scan recent change history",
    "Locate owners and escalation paths",
    "Gather comparable benchmarks",
  ],
  forager: [
    "Query metrics store",
    "Fetch logs · last 24h",
    "Run search over document index",
    "Call ticketing API",
    "Execute test shard",
    "Pull dependency manifests",
    "Sample 200 records",
    "Export dashboard data",
  ],
  builder: [
    "Draft findings report",
    "Synthesize recommendations",
    "Write patch proposal",
    "Assemble event timeline",
    "Build comparison table",
    "Outline rollout plan",
  ],
  guard: [
    "Verify citations and sources",
    "Check policy compliance",
    "Red-team the draft",
    "Cross-check reported numbers",
    "Review for regressions",
  ],
  keeper: [
    "Recall related episodes",
    "Index new artifacts",
    "Compact working context",
    "Write summary to long-term memory",
  ],
};

export const QUERIES: Record<Caste, readonly Caste[]> = {
  orchestrator: ['keeper'],
  scout: ['keeper', 'forager'],
  forager: ['scout', 'keeper'],
  builder: ['scout', 'keeper', 'forager'],
  guard: ['builder', 'scout'],
  keeper: ['scout'],
};

export const FAILURES = [
  "Tool gateway timeout after 30s",
  "Upstream returned malformed JSON",
  "Context limit exceeded — needs split",
  "Source document unavailable",
  "Assertion failed on numeric cross-check",
  "Rate limited by external API",
];

export const LOGS: { level: 'info' | 'warn'; caste: Caste; text: string }[] = [
  { level: 'info', caste: 'orchestrator', text: "Rebalanced queue across idle agents" },
  { level: 'info', caste: 'keeper', text: "Context at 71% — compacting episodic memory" },
  { level: 'warn', caste: 'forager', text: "Tool gateway nearing rate limit (82%)" },
  { level: 'info', caste: 'scout', text: "Cache hit on prior survey; skipping refetch" },
  { level: 'warn', caste: 'guard', text: "Low-confidence claim flagged for review" },
  { level: 'info', caste: 'builder', text: "Draft split into 3 sections for parallel review" },
];

export const MODELS: Record<Caste, readonly string[]> = {
  orchestrator: ['hx-large'],
  scout: ['hx-medium', 'hx-small'],
  forager: ['hx-small'],
  builder: ['hx-large', 'hx-medium'],
  guard: ['hx-medium'],
  keeper: ['hx-small'],
};

export const CASTE_PREFIX: Record<Caste, string> = {
  orchestrator: 'orc',
  scout: 'sct',
  forager: 'frg',
  builder: 'bld',
  guard: 'grd',
  keeper: 'kpr',
};

export const CASTE_NAME: Record<Caste, string> = {
  orchestrator: "Orchestrator",
  scout: "Scout",
  forager: "Forager",
  builder: "Builder",
  guard: "Guard",
  keeper: "Keeper",
};
