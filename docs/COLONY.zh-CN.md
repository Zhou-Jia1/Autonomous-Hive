# Colony mode: how the hive actually works

Status (2026-11-09): implemented, tested and running end to end with the Alveary console.
Code: `hive/colony.py`, `hive/comb.py`, `hive/swarm.py`, `hive/colony_api.py`, `hive/protocol.py`.

## 1. Why the old design was not a hive

The original runtime is a good **task runtime**. It is not a hive. Its coordination is a hierarchical task tree:

- Each task runs as an anonymous loop of model turns. No agent exists between turns, so nothing can learn, specialise, build a reputation or be held accountable.
- Coordination is vertical only. A parent spawns children and waits for them. Siblings never see each other's work, so they cannot build on it, disagree with it or divide it up.
- Verification is one verifier, so one model call decides what counts as done.
- "Hive" mode means the model picks its own next step. It does not mean many agents solve the problem together.

Several agents running side by side under a "hive" label is exactly what the user asked us to avoid. The coordination layer was therefore **replaced**. The infrastructure under it is sound and was **kept**: the document store with versions and events, leases and epochs, budget reservations, tools and their operation ledger, ACLs, evidence validation and memory. The older modes (`orchestrated`, `hybrid`, `hive`) still work unchanged. A task cannot switch into or out of `colony`, because the two are different execution models.

## 2. The model in one picture

```
            stimulus (open work on the comb)
                     │
   ┌─────────────────▼─────────────────┐
   │   COMB  (shared blackboard)       │   agents only coordinate through it
   │   question ─┬─ finding (evidence) │
   │             └─ candidate ── critique (support / refute, lens)
   │   pheromone on every cell: rises with use, evaporates
   └──────┬───────────────▲────────────┘
 offers   │               │ contributions (validated)
          ▼               │
   ┌──────────────────────┴────────────┐
   │   COLONY  (persistent agents)     │
   │   castes set starting thresholds; │
   │   thresholds, reputation, load    │
   │   change with every turn          │
   └───────────────────────────────────┘
```

- **Agents are persistent.** Each tenant has a colony (13 agents by default: 1 orchestrator, 3 scouts, 2 foragers, 3 builders, 3 guards, 1 keeper). An agent has an identity, a caste, a response threshold for every kind of work, a Beta reputation, statistics and a load average. All of these survive across missions.
- **Nobody assigns work.** Open work on the comb emits stimulus. Agents respond according to their thresholds.
- **Agents coordinate only through the comb** (stigmergy). They do not message each other's prompts. They read the cells, add to them and mark them.
- **A result is accepted by a quorum of independent reviewers,** never by its author.

## 3. Kinds of work

| Work | Stimulus comes from | Allowed actions | Output on the comb |
|---|---|---|---|
| `decompose` | a mission with too few sub-questions | ask, rest, escalate | up to 8 sub-questions (duplicates rejected at write time) |
| `investigate` | open questions, weighted by attention and how unanswered they are | tool, report, ask, rest, escalate | findings, each tied to operation receipts as evidence |
| `propose` | covered questions and no open candidate | tool, propose, ask, rest | a candidate answer that must build on findings |
| `evaluate` | open candidates still short of reviews | tool, critique, rest | a support or refute critique under a review lens |
| `refine` | refuted or contested candidates | tool, refine, rest | a new revision that supersedes the old one |

Castes only set **starting** thresholds (a guard starts at θ = 0.35 for `evaluate` and 3.4 for `propose`). Specialisation then comes from experience.

## 4. Algorithms

### 4.1 Response thresholds (who does what)

An agent engages with offered work of stimulus `s` with probability

    P = s² / (s² + θ²)                 (Bonabeau, Theraulaz & Deneubourg, 1996)

After each turn, the threshold for the work the agent performed drops by 0.06, and every other threshold rises by 0.012 (Theraulaz et al., 1998). Thresholds are clamped to [0.15, 6]. Repeating a kind of work makes an agent more likely to take it again, and unused skills fade. This is how a division of labour **emerges**. The colony reports it as a 0–1 index computed from the entropy of each agent's work mix.

### 4.2 Allocation (matching, not a free-for-all)

Each scheduler tick builds the offers for every running mission. Each offer has a stimulus, a capacity (how many agents it may take) and a focus cell. It then pairs free agents with offers globally:

1. Score every (agent, offer) pair by affinity, then engagement probability, then stimulus.
2. Draw stochastically in that order, respecting each offer's capacity and the free slots of the runtime.
3. Apply shaping rules. An author never reviews its own candidate. An agent reviews a given candidate at most once. Refining someone else's candidate costs ×1.6 threshold. Scouts are biased toward research questions and foragers toward data questions.

Offer capacities stop the colony from piling onto one cell. Exploitation damping lowers investigation once candidates are open, and lowers proposals while a refuted candidate is repairable. This avoids the usual swarm failures of endless exploration and duplicate drafts.

### 4.3 Pheromone (what deserves attention)

Every cell carries a pheromone level τ, read as `τ · exp(−age / 900 s)`, in [0.05, 8]:

- Asking a question, reporting a finding and supporting a candidate **deposit** pheromone. Support adds 0.8 × the reviewer's weight.
- Supporting one candidate **cross-inhibits** its competitors (−0.25 × weight). A refute removes 0.6 × weight × severity.
- Answered questions lose pheromone, so attention moves on.

### 4.4 Quorum (when the colony commits)

For each candidate, a tally counts the reviews of everyone **except the author**. Each reviewer's vote is weighted by reputation, clamped to [0.25, 1] so newcomers still count. Severity weights are minor 0.35, major 1 and critical 2.

- **Quorum** is the task's explicit `quorum`, else 3 if there are acceptance criteria, else 2. It drops by 1 once 80 % of the step budget is spent.
- **Commit** when supporters ≥ quorum, support ≥ 2 × refute, and there is no critical refutation.
- **Refuted** when refute ≥ 0.75 × quorum and refute > 2 × support.
- Otherwise the candidate stays pending, and more reviewers are recruited.

Reviewers rotate through four lenses (evidence, acceptance, adversarial, consistency), so a quorum is not just copies of one review.

On commit, the runtime does the following in order:

1. Mark the candidate committed and announce the consensus.
2. Write the **verified** artifact, which carries the consensus record: candidate, revision, quorum, supporters, refuters and weights.
3. Complete the mission.
4. Settle reputation: supporters and the author are confirmed; refuters of the winning revision take a β hit; constructive critics of earlier revisions and contributors of findings get credit.
5. Distil an experience card into memory.

### 4.5 Reputation (whose voice counts)

Reputation is a Beta(α, β) posterior (prior 2, 1) over how often an agent's contributions are confirmed by the rest of the colony. It sets vote weight and breaks ties in allocation.

### 4.6 Brood regulation (how big the colony is)

Each tick compares demand per caste (from the open offers) with supply. A pressure above 1.5 for 3 consecutive checks spawns an agent of that caste. Zero work at pressure below 0.2 for 60 checks retires the least reputable idle member. Both respect per-caste limits (for example guards 2–10, orchestrators 1–3). A short lease on the colony document makes this safe with several runtime nodes. Administrators can switch regulation off or change the limits.

### 4.7 Failure handling

- Every contribution is validated before it touches the comb:
  - findings need operation receipts;
  - a proposal must build on findings when findings exist;
  - acceptance criteria need evidence;
  - output that repeats a refuted, superseded or open candidate is rejected;
  - an agent cannot critique its own candidate or review one candidate twice.
- A rejected contribution is a fault. Six consecutive faults block the mission with a reason.
- Provider errors back off when transient and block the mission otherwise. Permission errors block. Unknown external writes block until reconciled.
- **Budget exhaustion never becomes "completed".** The best candidate is kept as an *unverified* artifact, and the mission is blocked with `execution_budget`.
- If the colony has had no work it can do on a mission for 120 s (no open questions, candidates or reviews), the mission is blocked with that reason rather than left running.

## 5. Interfaces

| Endpoint | Purpose |
|---|---|
| `POST /api/tasks` with `mode: "colony"` (optional `quorum` 1–7) | Start a mission |
| `GET /api/tasks/{id}/comb` | The mission's comb: cells, tallies, coverage |
| `GET /api/colony` | Roster, thresholds, reputation, regulation, division-of-labour index |
| `POST /api/colony/agents` `{caste}` · `POST /api/colony/agents/{id}/pause\|resume\|retire` | Admin: change the colony |
| `PATCH /api/colony/settings` `{regulation, limits}` | Admin: regulation |
| `WS /api/hive/ws` | Hive Protocol v1 stream for the Alveary console |

The WebSocket accepts only allowed origins (`HIVE_ALLOWED_ORIGINS`, else localhost and the server's own host). It authenticates with the `hive_session` cookie or a `hello.token`. Without a valid session it sends an `unauthorized` error frame and closes with code 4401. The session is re-checked every 30 s. The stream is a snapshot followed by gap-free deltas, kept in causal order: an event is never sent ahead of the state it depends on. Projection rules:

| Backend | Console |
|---|---|
| colony mission | objective (orchestrator) |
| sub-question / finding / candidate / critique | sub-task of caste scout / forager / builder / guard, phases 0–3 |
| candidate committed / superseded / refuted | done / cancelled / failed |
| unanswered question or open candidate when the mission ends | cancelled |
| blocked mission (e.g. budget exhausted) | failed, `retryable: true`, with the reason; re-announced as running if resumed |
| agent turn | `agent.state` with its focus cell |
| consensus open / vote / close | `consensus.*` |
| metrics | derived from observed turns, cells, tokens and faults (no synthetic numbers) |

Commands: `objective.submit` (this needs an enabled model and an active authorization, otherwise the error names the Setup section that fixes it), `task.cancel` (whole objectives only) and `agent.pause|resume|spawn|retire` (admins only).

## 6. Running it

```bash
# repository root: build the console for the backend (served at /console)
npm run build:hive
# backend
cd backend && uv run hive serve --port 8000
# open http://localhost:8000/console/ → create an account → Setup → Model + Authorization → K to give an objective
```

During console development, run `npm run dev:hive` in the repository root. Vite proxies `/api` (including the WebSocket) to `HIVE_BACKEND`, which defaults to `http://127.0.0.1:8000`.

**Rehearsal model.** `uv run python scripts/rehearsal_model.py` serves a *scripted*, OpenAI-compatible endpoint on port 8010. It is not an AI. It lets you watch the full pipeline without an API key. It answers only colony turns and the connection test, and returns HTTP 400 for anything else. Name the provider accordingly, for example "Rehearsal model (scripted, not AI)".

## 7. Verification

- `tests/test_colony.py` (11 tests): threshold dynamics, pheromone, tally and quorum policy, offers and capacities, the colony lifecycle and regulation. It also runs a full mission through refutation, refinement and quorum with ≥ 5 contributors and no self-review, plus budget exhaustion, invalid contributions, refused mode switches and vote weights.
- `tests/test_protocol.py` (3 tests): a real server and WebSocket client. It checks origin and auth refusal, then runs a mission submitted through console commands. It asserts a gap-free sequence, the event set, consensus approval and metrics. Every frame is also validated against the console's own zod schema. A third test covers how blocked, closed and resumed missions are projected.
- Full suite on 2026-11-09: 235 passed, 12 skipped. `ruff check` is clean.
- Live rehearsal in the browser: three objectives went through sign-up, Setup, submit and the colony to a verified artifact. They took 18.8 to 29.2 s and 7 to 11 model turns each. One reached its verified answer only after guards refuted v1 and a builder refined it to v2.

## 8. Known limits and next steps

- No evaluation with a real model has been recorded yet. The colony's behaviour with an actual LLM (decomposition quality, honest critiques) needs a benchmark set.
- Experience retrieval still uses term overlap. BM25 with CJK bigrams is planned.
- Model routing is priority plus latency. A bandit over success, latency and cost is planned.
- Tool stigmergy (trails of which tools worked for which kind of question) is planned.
