export type FieldDefinition = {
  name: string;
  label: string;
  type?: string;
  initial?: string;
  required?: boolean;
  hint?: string;
  min?: number;
  max?: number;
};

export const resourceFields: Record<string, FieldDefinition[]> = {
  goals: [
    { name: "name", label: "Goal name", required: true },
    { name: "objective", label: "Standing goals", type: "textarea", required: true },
    {
      name: "interval_seconds",
      label: "Check interval (seconds)",
      type: "number",
      initial: "3600",
      min: 60,
      hint: "At least 60 seconds. Leave blank for event-only triggers.",
    },
    { name: "event_type", label: "Trigger event (optional)" },
    { name: "provider_id", label: "Model", type: "provider", required: true },
    { name: "grant_id", label: "Authorization", type: "grant", required: true },
    {
      name: "token_budget",
      label: "Token budget per task",
      type: "number",
      min: 100,
      hint: "Leave blank for no limit.",
    },
    { name: "scope", label: "Visibility", type: "scope" },
  ],
  workflows: [
    { name: "name", label: "Workflow name", required: true },
    { name: "description", label: "When to use" },
    {
      name: "steps",
      label: "Steps (JSON)",
      type: "json",
      initial:
        '[\n {"id":"investigate","goal":"Gather evidence for the objective","depends_on":[],"mode":"hive"},\n {"id":"deliver","goal":"Summarize verified results","depends_on":["investigate"],"mode":"hybrid"}\n]',
      required: true,
      hint: "Each step needs a unique id, a goal and depends_on. Dependencies must not form cycles.",
    },
    { name: "scope", label: "Visibility", type: "scope" },
  ],
  grants: [
    { name: "name", label: "Grant name", required: true },
    {
      name: "tools",
      label: "Allowed tools",
      initial:
        "files.read,files.write,files.list,json.query,artifacts.read,web.search,web.read",
      required: true,
    },
    {
      name: "domains",
      label: "Allowed HTTP domains (comma-separated)",
      hint: "HTTP requests and downloads use these domains. *.example.com matches subdomains only. List example.com separately for the root. Public search and reading follow a separate network policy.",
    },
    {
      name: "credential_ids",
      label: "Allowed credential IDs (comma-separated)",
      hint: "Copy IDs from Credentials. Leave blank to allow none. Use * to allow all credentials you own.",
    },
    {
      name: "daily_tokens",
      label: "Daily token budget",
      type: "number",
      min: 100,
      hint: "Leave blank for unlimited tokens. Usage is still recorded.",
    },
    { name: "expires_at", label: "Expiration (optional)", type: "datetime-local" },
    {
      name: "tool_timeout_seconds",
      label: "Tool timeout (seconds)",
      type: "number",
      initial: "120",
      min: 1,
      max: 86400,
      required: true,
    },
    {
      name: "max_download_bytes",
      label: "Download limit (bytes)",
      type: "number",
      initial: "100000000",
      min: 1024,
      max: 100000000000,
      required: true,
    },
    {
      name: "allow_private_network",
      label: "Allow private network access",
      type: "checkbox",
      hint: "Enable only for authorized private services required by the task.",
    },
  ],
  settings: [
    { name: "name", label: "Connection name", required: true },
    {
      name: "base_url",
      label: "API base URL",
      initial: "https://api.openai.com/v1",
      type: "url",
      required: true,
    },
    { name: "model", label: "Model ID", required: true },
    { name: "api_key", label: "API Key", type: "password" },
    {
      name: "output_token_parameter",
      label: "Output limit parameter",
      initial: "max_tokens",
      required: true,
      hint: "Use max_tokens or max_completion_tokens as required by the provider.",
    },
    {
      name: "priority",
      label: "Routing priority",
      type: "number",
      initial: "0",
      min: -10,
      max: 10,
      required: true,
    },
    { name: "enabled", label: "Enable connection", type: "checkbox", initial: "true" },
    {
      name: "max_output_tokens",
      label: "Output token limit per call",
      type: "number",
      initial: "4096",
      min: 256,
      max: 65536,
      required: true,
    },
    {
      name: "timeout_seconds",
      label: "Timeout (seconds)",
      type: "number",
      initial: "120",
      min: 5,
      max: 600,
      required: true,
    },
  ],
  credentials: [
    { name: "name", label: "Credential name", required: true },
    {
      name: "headers",
      label: "HTTP headers (JSON)",
      type: "json",
      initial: "{}",
      required: true,
      hint: "Enter a JSON object with header names and string values. Headers are encrypted when saved and hidden from the list.",
    },
  ],
  capabilities: [
    {
      name: "name",
      label: "Capability ID",
      initial: "custom.lookup",
      required: true,
    },
    {
      name: "description",
      label: "Description",
      type: "textarea",
      required: true,
    },
    { name: "kind", label: "Execution method", type: "kind" },
    {
      name: "input_schema",
      label: "Input JSON Schema",
      type: "json",
      initial: '{"type":"object"}',
      required: true,
    },
    {
      name: "output_schema",
      label: "Output JSON Schema",
      type: "json",
      initial: '{"type":"object"}',
      required: true,
    },
    {
      name: "configuration",
      label: "Execution settings (JSON)",
      type: "json",
      initial: '{"url":"https://example.com/api","method":"POST"}',
      required: true,
      hint: "HTTP requires url and method. Python requires code. Use a credential for sensitive headers.",
    },
    {
      name: "credential_id",
      label: "HTTP credential (optional)",
      type: "credential",
      hint: "Saved as configuration.credential_id. The task grant must also allow that ID.",
    },
    {
      name: "test_cases",
      label: "Test cases (JSON)",
      type: "json",
      initial: "[]",
      required: true,
      hint: "Include input and expected in each case. Add at least one before verifying.",
    },
    { name: "scope", label: "Visibility", type: "scope" },
  ],
};
