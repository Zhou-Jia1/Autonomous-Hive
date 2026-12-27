/**
 * Validate server frames (JSON Lines) against the console's Hive Protocol schema.
 * Used by the backend's protocol tests:  npx tsx scripts/validate-frames.ts frames.jsonl
 */
import { readFileSync } from 'node:fs';
import { ServerFrame } from '../src/protocol/schema';

const lines = readFileSync(process.argv[2], 'utf8').split('\n').filter(Boolean);
let invalid = 0;
lines.forEach((line, index) => {
  const frame = JSON.parse(line);
  const result = ServerFrame.safeParse(frame);
  if (!result.success) {
    invalid++;
    const issues = result.error.issues.map((issue) => `${issue.path.join('.')}: ${issue.message}`).join('; ');
    console.error(`#${index} ${frame.type}: ${issues}`);
  }
});
console.log(JSON.stringify({ frames: lines.length, invalid }));
process.exit(invalid ? 1 : 0);
