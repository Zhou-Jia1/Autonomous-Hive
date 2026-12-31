import fs from 'node:fs';
import path from 'node:path';
import { execFileSync } from 'node:child_process';
import { createPlan } from './dist/core/planner.js';
import { startRun, resumeRun } from './dist/core/run.js';
import { createClient } from './dist/models/factory.js';
import { configSchema } from './dist/schema/config.js';
import { EventStore } from './dist/store/events.js';
import { gitCommand, GIT_IDENTITY } from './dist/worker/worktree.js';
import { repoMap, runReadTool } from './dist/core/repo.js';
import { runCommand } from './dist/worker/commands.js';

const root = process.env.HIVE_SWARM_JOB_ROOT || '/work';
const repo = path.join(root, 'repository');
const output = path.join(root, 'output');
fs.mkdirSync(output, { recursive: true });
const input = JSON.parse(fs.readFileSync(path.join(root, 'input.json'), 'utf8'));
const config = configSchema.parse(input.config);
const dbPath = path.join(output, 'events.sqlite');
const controller = new AbortController();
process.once('SIGTERM', () => controller.abort());
process.once('SIGINT', () => controller.abort());

function save(name, value) {
  const file = path.join(output, name);
  fs.writeFileSync(file + '.tmp', JSON.stringify(value));
  fs.renameSync(file + '.tmp', file);
}

function plannerContext(events, runId, baseSha) {
  const planner = createClient('planner', config);
  return {
    client: planner.client, modelName: planner.model,
    emit: event => events.append({ ...event, runId }),
    limits: config.task, maxPlanRetries: config.maxPlanRetries,
    commandPolicy: config.commandPolicy,
    fileExists: file => { try { gitCommand(repo, ['cat-file', '-e', `${baseSha}:${file}`]); return true; } catch { return false; } },
    workerModels: [config.worker.model],
    repo: { baseSha, map: repoMap(repo, baseSha), maxToolTurns: config.planner.maxToolTurns,
      runTool: (name, args) => runReadTool(repo, baseSha, name, args, config.planner) },
  };
}

async function run() {
  fs.mkdirSync(process.env.HOME || '/tmp/home', { recursive: true });
  // Docker Desktop maps Windows bind-mount ownership differently from the
  // non-root execution user. This container mounts exactly one isolated job.
  execFileSync('git', ['config', '--global', '--add', 'safe.directory', '*']);
  if (!fs.existsSync(path.join(repo, '.git'))) {
    gitCommand(repo, ['init', '--initial-branch=main']);
    gitCommand(repo, ['config', 'core.autocrlf', 'false']);
    gitCommand(repo, ['add', '-A']);
    gitCommand(repo, [...GIT_IDENTITY, 'commit', '--allow-empty', '-m', 'Hive isolated source snapshot']);
  }
  const baseSha = gitCommand(repo, ['rev-parse', 'HEAD']);
  if (!input.resume_run_id) {
    for (const command of input.setup_commands || []) {
      const result = await runCommand(command, repo, config.commandPolicy);
      if (result.exitCode !== 0) throw new Error(`Dependency setup failed with exit code ${result.exitCode}`);
    }
  }
  let plan = input.plan;
  if (!plan && !input.resume_run_id) {
    const events = new EventStore(dbPath);
    try { plan = await createPlan(plannerContext(events, 'planning', baseSha), input.goal); }
    finally { events.close(); }
  }
  if (plan && !plan.globalAcceptance?.length) throw new Error('Set at least one global acceptance command before submitting a coding task.');
  save('plan.json', plan || {});
  if (input.phase === 'plan') return { state: 'planned', plan, base_sha: baseSha };
  const options = { repoRoot: repo, dbPath, signal: controller.signal };
  const result = input.resume_run_id
    ? await resumeRun({ ...options, runId: input.resume_run_id })
    : await startRun({ ...options, request: input.goal, config, plan });
  save('engine-result.json', result);
  if (result.integrationBranch) {
    const candidateSha = gitCommand(repo, ['rev-parse', result.integrationBranch]);
    const files = gitCommand(repo, ['diff', '--name-only', baseSha, candidateSha]).split('\n').filter(Boolean);
    fs.writeFileSync(path.join(output, 'changes.patch'), execFileSync('git', ['diff', '--binary', baseSha, candidateSha], { cwd: repo, maxBuffer: 50 * 1024 * 1024 }));
    execFileSync('git', ['archive', '--format=zip', '--output=' + path.join(output, 'candidate.zip'), candidateSha], { cwd: repo });
    return { ...result, base_sha: baseSha, candidate_sha: candidateSha, changed_files: files,
      delivery: result.state === 'passed' ? 'verified_candidate' : 'partial_candidate', merged_into_source: false };
  }
  return { ...result, base_sha: baseSha };
}

try { save('result.json', await run()); }
catch (error) {
  save('result.json', { state: controller.signal.aborted ? 'stopped' : 'failed',
    reason: String(error?.message || 'The coding task failed.').replaceAll(process.env.HIVE_SWARM_MODEL_KEY || '\0', '[redacted]').slice(0, 2000) });
  process.exitCode = 1;
}
