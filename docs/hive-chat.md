# Hive Chat and specialist handoffs

[Home](../README.md) · [简体中文](hive-chat.zh-CN.md) · [Source index](features.md)

Type in **Message Hive** at the bottom of the 3D console. Each signed-in account has a private conversation history. A short question can stay in chat. Work that needs files, tools or independent review can continue on the blackboard under the same root ID.

| Mode | What happens | Example |
| --- | --- | --- |
| Direct | A conversational model answers without worker tools. | Explain what a lease is. |
| Auto | The model can answer or request a single handoff to Hive. Attachments start a work run. | Check the claims in this brief. |
| Swarm | A native hybrid task starts immediately. The worker chooses its next action, subject to the current grant. | Prepare a report and check the evidence. |

**Auto** is a work decision. The **Model** selector is separate. Pin a connection to keep a conversation with one provider, or opt into **Routing policy · my models** when creating a chat. Policy routing can send the bounded context to different enabled providers belonging to the signed-in account.

## Try a handoff without an API key

1. [Start the runtime](../README.md#quick-start) and sign in to a fresh local account. In another terminal, run the scripted model from the same project with its Python environment.
   ```sh
   python scripts/rehearsal_model.py --chat --port 8010
   ```
2. In the console settings, add an OpenAI-compatible connection named `Parcel rehearsal` with base URL `http://127.0.0.1:8010/v1` and model `rehearsal-scripted`. The local fixture ignores the key. Use an active task grant. This exercise makes no file or network tool calls.
3. Start a new chat, choose that connection and **Auto**. Send **Count 20 and 22 parcels.** including the period. The script recognizes this exact sentence. It requests a handoff, dispatches a parcel specialist and returns the sum for independent review.
4. Expect **Rehearsal result: 42 parcels (20 + 22).** Open the task and select **Evaluate run**. Check the verified delivery and one specialist handoff. Send the same sentence in **Direct** to see a streamed reply without a task handoff.

The model is scripted. Leases, storage, provider requests, budget settlement, validation and proof checks use the actual backend. The downloadable single-file demo is a separate browser simulation. It has no backend and clears its chats and preferences on reload.

## What crosses the blackboard

```mermaid
flowchart LR
    U[Private message] --> C{Work mode}
    C -->|Direct| A[Reply]
    C -->|Swarm or Auto handoff| R[Root run and budget]
    R --> B[(Blackboard)]
    B -->|Claim| W[Worker]
    W -->|Compact handoff| B
    W -->|Independent branches| S[Scoped children]
    S -->|Evidence| B
    W -->|Candidate| V[Independent review]
    V -->|Verified delivery| A
    V -->|Revision| B
    W -. Optional .-> M[Read-only MCP example]
```

- A specialist handoff releases the lease and keeps the task ID. The next worker inherits a named specialty, the next step, a summary, evidence references and an equal or smaller tool scope. A stale lease cannot publish. A repeated handoff with the same evidence is rejected. Workers do not forward private scratchpads.
- A spawn creates separate child tasks. A placement handoff moves work between hosts. They solve different problems. Fixed workflow steps, independent reviewers and externally managed jobs cannot rewrite their own assignments through this handoff.
- The separate Colony mode still uses contributions, critiques and quorum on the comb. The chat's Swarm shortcut starts hybrid work. It does not force a committee vote on each question.
- [Optional business tools](../integrations/fulfillment/README.md) register through MCP. The runtime has no finance router, ERP installation or authority to post to a ledger.

## Memory, files and recovery

**Memory** lets you save, edit or forget individual preferences. Try `Remember: put the conclusion first.` Repeated patterns can appear as suggestions for your approval. Saved preferences can inform future chats on the same account. They cannot expand a grant. Forgetting a preference removes it from active recall. It does not erase the original conversation, audit data or any copies already sent to a provider. Keep secrets out of prompts.

A simple file-capability question such as `Can you read and write local files?` is answered from the available tools. It does not create a test file. Files used by a worker live inside the authorized task workspace. Send attachments with Auto or Swarm. They travel with a single idempotent turn submission.

OpenAI-compatible chat streams text when the provider supports streaming. Responses and Anthropic connections deliver a buffered answer. A dropped browser connection reloads a verified snapshot. **Resume** continues a paused or blocked turn after the cause is resolved. When an external write is uncertain, reconcile its receipt in the workspace first.

## Limit spend and evaluate a release

Open the mode selector. Optional limits apply to the **next message** and reset on acceptance. For ordinary goals, use the task form. Set prices per million input and output tokens under **Routing & costs**. Enter the currency exactly as configured.

A transaction reserves the estimated input and maximum permitted output against the root. Calls by children and reviewers share that balance. The router first tries eligible full-length replies, then a shorter reply if at least 256 output tokens fit. A pinned connection never silently changes. A monetary limit excludes unpriced or mismatched models. There is no currency conversion. Missing usage, delays and expired leases can consume the hold. A larger reported debit is retained and can block later calls.

This is dispatch control at configured rates. It cannot cancel a request already sent, bind a provider's invoice or price external tools. Compare [usage with actual invoices](runtime.md) before claiming savings.

| Endpoint | Result |
| --- | --- |
| `GET /api/tasks/{id}/budget` | Root usage, outstanding reservations, remaining allowance and any estimated overrun |
| `POST /api/tasks/{id}/evaluate` | Proof checks, evidence count, steps, tokens, handoffs and optional baseline comparison |
| `GET /api/chat/sessions/{id}/stream` | Private refresh hints with a cursor. Read the session for content. |

Use **Evaluate run** on a native root or open **Mission replay** on a colony. For CI, put a list like this in `cases.json` and replace the IDs with completed runs in your account.

```json
[
  {
    "id": "candidate_root_id",
    "check": {
      "baseline_id": "earlier_root_id",
      "expected": {"answer": "Rehearsal result: 42 parcels (20 + 22)."},
      "max_steps": 8,
      "fail_on_token_increase": true
    }
  }
]
```

Provide `HIVE_EVAL_SESSION` through a local or CI secret store. Run `python scripts/evaluate_runs.py cases.json --origin http://127.0.0.1:8000`. The command uses existing sessions and read-only evaluation requests. Exit 0 means all cases passed, 1 means a failed or unavailable case, and 2 means invalid setup. No historical actions are re-executed.

A comparison requires matching goals, acceptance criteria, output schemas, workflow and knowledge references, and attached material revisions. Estimates are comparable only with settled meters and matching currencies. Changing live content behind a reference can still affect the result. The gate checks integrity, exact expected fields and thresholds. Human judgment or a domain-specific evaluator is still needed for open-ended quality.
