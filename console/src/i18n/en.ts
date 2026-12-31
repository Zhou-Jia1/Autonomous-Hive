/** Give actionable context to known service messages without changing wire data. */
const MESSAGES: Record<string, string> = {
  'Connect a model first (Setup → Model)': 'No enabled model connection. Enable one in Settings → Model and try again.',
  'Create a tool authorization first (Setup → Authorization)': 'Create a grant in Settings → Authorization first.',
  'Authorization grant is revoked or expired': 'This grant was revoked or expired. Check Settings → Authorization.',
  'The selected model provider is disabled': 'Enable the selected connection in Settings → Model.',
  'Configure a model provider before executing this task': 'Configure and enable a model connection before starting.',
  'Estimated model cost budget cannot be verified or would be exceeded.': 'Check the model prices, currency and budget in Routing and costs.',
  'Model providers are temporarily rate limited': 'Model providers are rate limiting requests. Waiting to retry.',
  'Model provider changed before dispatch': 'Model connection changed. Selecting again with the current settings.',
  'Model routing policy changed before dispatch': 'Routing policy changed. Selecting again with the current policy.',
  'Objective text is too short': 'Enter at least 3 characters for the objective.',
  'Use a filename without directory paths, device names or control characters': 'Use a name of up to 180 characters without paths, device names or control characters.',
  'File exceeds 100000000 bytes': 'Each attachment must be 100 MB or smaller.',
  'Invalid authentication token': 'Your session is invalid. Sign in again.',
};

export function systemText(text: string): string {
  if (Object.hasOwn(MESSAGES, text)) return MESSAGES[text];
  const prefix = /^(Fault: |Help requested: |Blocked: |Accept result: )(.*)$/s.exec(text);
  if (prefix && Object.hasOwn(MESSAGES, prefix[2])) return prefix[1] + MESSAGES[prefix[2]];
  return text;
}

/** User-defined names can be in any language. */
export function agentName(name: string): string {
  return name;
}

export const GROUP_LABEL = { Look: 'Look', Motion: 'Motion', Traffic: 'Traffic', Field: 'Activity', System: 'System' };
export const MODE_LABEL: Record<string, string> = { live: 'Live', simulated: 'Simulated', replay: 'Replay' };
export const TASK_LABEL: Record<string, string> = { queued: 'Queued', assigned: 'Assigned', running: 'Running', done: 'Done', failed: 'Failed', cancelled: 'Cancelled' };
export const VOTE_LABEL: Record<string, string> = { approve: 'Approve', reject: 'Reject', abstain: 'Abstain', approved: 'Approved', rejected: 'Rejected', 'no-quorum': 'No quorum' };

export function providerState(enabled: boolean) {
  return enabled ? { status: 'Enabled', action: 'Disable connection' } : { status: 'Disabled', action: 'Enable connection' };
}

export function countLabel(amount: number | null | undefined, singular: string, plural = singular + 's'): string {
  const n = amount ?? 0;
  return `${n.toLocaleString('en-US')} ${n === 1 ? singular : plural}`;
}
