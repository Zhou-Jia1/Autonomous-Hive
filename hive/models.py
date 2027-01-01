"""Validated public contracts shared by the API, model and execution runtime."""

from decimal import Decimal
from typing import Any, Literal

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, field_validator, model_validator

Mode = Literal["orchestrated", "hybrid", "hive", "colony"]
Scope = Literal["private", "team"]


class Contract(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator("input_schema", "output_schema", check_fields=False)
    @classmethod
    def validate_schema(cls, schema):
        pending = [schema]
        while pending:
            item = pending.pop()
            if isinstance(item, dict):
                for key in ("$ref", "$dynamicRef"):
                    if key in item and not str(item[key]).startswith("#"):
                        raise ValueError("Schema references must be local to the submitted contract")
                pending.extend(item.values())
            elif isinstance(item, list):
                pending.extend(item)
        try:
            Draft202012Validator.check_schema(schema)
        except SchemaError as exc:
            raise ValueError(f"Invalid JSON Schema: {exc.message}") from exc
        return schema


class RunCostBudget(Contract):
    """Estimated spend at configured rates for a whole task tree, in one currency."""

    currency: str = Field(pattern=r"^[A-Z]{3}$")
    amount: str = Field(
        pattern=r"^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,15})?$",
        description="Non-negative decimal string. No FX conversion. Unknown prices block dispatch.",
    )


class TaskCreate(Contract):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=30000)
    mode: Mode = "hybrid"
    scope: Scope = "private"
    priority: int = Field(default=0, ge=-10, le=10)
    grant_id: str | None = None
    provider_id: str | None = None
    workflow_id: str | None = None
    mcp_server_ids: list[str] | None = None
    knowledge_source_ids: list[str] | None = Field(default=None, max_length=200)
    start_paused: bool = False
    acceptance: list[str] = Field(default_factory=list)
    output_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    token_budget: int | None = Field(default=None, ge=100, le=100000000)
    max_steps: int = Field(default=60, ge=1, le=100000)
    cost_budget: RunCostBudget | None = None
    quorum: int | None = Field(
        default=None,
        ge=1,
        le=7,
        description="Colony mode: independent supporting reviews needed to commit (default 3 with acceptance criteria, else 2).",
    )


class GrantCreate(Contract):
    name: str = Field(min_length=1, max_length=200)
    tools: list[str] = Field(
        default_factory=lambda: [
            "files.read",
            "files.write",
            "files.list",
            "artifacts.read",
            "evidence.search",
            "json.query",
            "web.search",
            "web.read",
            "image.ocr",
            "capabilities.search",
            "materials.list",
            "materials.copy",
            "knowledge.search",
            "knowledge.read",
        ]
    )
    domains: list[str] = Field(default_factory=list)
    credential_ids: list[str] = Field(default_factory=list)
    expires_at: float | None = None
    daily_tokens: int | None = Field(default=None, ge=100)
    allow_private_network: bool = False
    max_download_bytes: int = Field(default=100_000_000, ge=1024, le=100_000_000_000)
    tool_timeout_seconds: int = Field(default=120, ge=1, le=86400)

    @field_validator("domains")
    @classmethod
    def domain_syntax(cls, values):
        domains = [value.strip().lower() for value in values if value.strip()]
        if any(value in {"所有", "所有的", "全部", "all"} for value in domains):
            raise ValueError("Enter a hostname. Use * for any public domain. Words such as \"all\" are not wildcards.")
        return domains


class ProviderPricing(Contract):
    """A user's flat token rates, never inferred from a vendor or model name."""

    currency: str = Field(pattern=r"^[A-Z]{3}$")
    input_per_million: Decimal = Field(ge=0, max_digits=18, decimal_places=9, allow_inf_nan=False)
    output_per_million: Decimal = Field(ge=0, max_digits=18, decimal_places=9, allow_inf_nan=False)


class ProviderRoutingProfile(Contract):
    """Settings for ordinary hive turns, independent of specialist protocol bindings."""

    api_format: Literal["openai", "openai-responses", "anthropic"] = "openai"
    reasoning_effort: Literal["minimal", "low", "medium", "high", "xhigh"] | None = None
    pricing: ProviderPricing | None = None

    @model_validator(mode="after")
    def validate_protocol(self):
        if self.api_format == "anthropic" and self.reasoning_effort in {"minimal", "xhigh"}:
            raise ValueError("This protocol supports low, medium or high reasoning effort.")
        return self


class ProviderCreate(Contract):
    name: str = Field(min_length=1)
    base_url: str = "https://api.openai.com/v1"
    model: str = Field(min_length=1)
    api_key: str = ""
    max_output_tokens: int = Field(default=4096, ge=256, le=65536)
    timeout_seconds: int = Field(default=120, ge=5, le=600)
    priority: int = Field(default=0, ge=-10, le=10)
    enabled: bool = True
    output_token_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    routing: ProviderRoutingProfile | None = None


class ProviderProbe(Contract):
    provider_id: str | None = None
    base_url: str | None = Field(default=None, min_length=1)
    model: str | None = Field(default=None, min_length=1)
    api_key: str | None = None
    max_output_tokens: int = Field(default=1024, ge=256, le=65536)
    timeout_seconds: int = Field(default=60, ge=5, le=600)
    output_token_parameter: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    routing: ProviderRoutingProfile | None = None


class MCPRetrieval(Contract):
    """Opt-in mapping to the native, structured public retrieval contract."""

    search_tool: str | None = Field(default=None, min_length=1, max_length=200)
    read_tool: str | None = Field(default=None, min_length=1, max_length=200)
    priority: int = Field(default=100, ge=0, le=10000)

    @model_validator(mode="after")
    def mapped_tool(self):
        if not self.search_tool and not self.read_tool:
            raise ValueError("A search route needs at least one search or reading tool.")
        return self


class MCPServerCreate(Contract):
    name: str = Field(min_length=1, max_length=200)
    transport: Literal["streamable_http", "sse", "stdio"] = "streamable_http"
    url: str | None = None
    command: str | None = None
    args: list[str] = Field(default_factory=list, max_length=100)
    image: str | None = Field(default=None, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._/:@-]{0,200}$")
    headers: dict[str, str] | None = None
    env: dict[str, str] | None = None
    enabled: bool = True
    scope: Scope = "private"
    modes: list[Mode] = Field(default_factory=lambda: ["orchestrated", "hybrid", "hive", "colony"])
    stages: list[Literal["worker", "workflow", "verifier", "diagnostic"]] = Field(
        default_factory=lambda: ["worker", "workflow", "verifier", "diagnostic"]
    )
    allowed_tools: list[str] | None = None
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    allow_private_network: bool = False
    retrieval: MCPRetrieval | None = None

    @model_validator(mode="after")
    def transport_configuration(self):
        if self.transport == "stdio" and not self.command:
            raise ValueError("STDIO servers require a startup command.")
        if self.transport != "stdio" and not self.url:
            raise ValueError("HTTP and SSE servers require a connection URL.")
        for values in (self.headers or {}, self.env or {}):
            if any("\n" in key + value or "\r" in key + value for key, value in values.items()):
                raise ValueError("Headers and environment variables cannot contain line breaks.")
        return self


class MCPToolSchema(Contract):
    name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    output_schema: dict[str, Any] | None = None


class Step(Contract):
    id: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_-]+$")
    goal: str = Field(min_length=1)
    depends_on: list[str] = Field(default_factory=list)
    mode: Mode = "hybrid"
    output_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})


class WorkflowCreate(Contract):
    name: str = Field(min_length=1)
    description: str = ""
    scope: Scope = "private"
    steps: list[Step] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def acyclic(self):
        graph = {step.id: step.depends_on for step in self.steps}
        if len(graph) != len(self.steps):
            raise ValueError("Step ids must be unique")
        visited, active = set(), set()

        def visit(node):
            if node not in graph:
                raise ValueError(f"Unknown dependency {node}")
            if node in active:
                raise ValueError("Workflow contains a cycle")
            if node in visited:
                return
            active.add(node)
            for dependency in graph[node]:
                visit(dependency)
            active.remove(node)
            visited.add(node)

        for node in graph:
            visit(node)
        return self


class TaskTemplateCreate(Contract):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    prompt: str = Field(min_length=1, max_length=30000)
    mode: Mode = "hybrid"
    scope: Scope = "private"
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    output_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    acceptance: list[str] = Field(default_factory=list, max_length=100)


class ChildSpec(Contract):
    title: str = Field(min_length=1, max_length=200)
    goal: str = Field(min_length=1, max_length=30000)
    acceptance: list[str] = Field(default_factory=list)
    tools: list[str] | None = Field(
        default=None, description="Exact subset of parent tools. An empty list means no tools."
    )
    output_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})

    @field_validator("tools", "acceptance")
    @classmethod
    def nonempty_items(cls, items):
        if items is None:
            return None
        if any(not item.strip() for item in items):
            raise ValueError("Child requirements and tool names cannot be blank")
        return list(dict.fromkeys(item.strip() for item in items))


class Lesson(Contract):
    problem: str = Field(min_length=1, max_length=2000)
    root_cause: str = Field(max_length=2000)
    solution: str = Field(min_length=1, max_length=4000)
    conditions: list[str] = Field(default_factory=list)


class ProgressFinding(Contract):
    statement: str = Field(min_length=1, max_length=1000)
    evidence: list[str] = Field(default_factory=list, max_length=10)


class ProgressCheckpoint(Contract):
    """Public work products and unresolved questions, never private scratch reasoning."""

    summary: str = Field(default="", max_length=1000)
    findings: list[ProgressFinding] = Field(default_factory=list, max_length=20)
    open_questions: list[str] = Field(default_factory=list, max_length=20)
    next_step: str = Field(default="", max_length=1000)

    @model_validator(mode="after")
    def compact(self):
        if len(self.model_dump_json().encode()) > 8000:
            raise ValueError(
                "Progress must be distilled to at most 8000 bytes; keep source receipts separately"
            )
        return self


class SpecialistHandoff(Contract):
    """Delegate the next turn on the same goal without changing authority."""
    specialty: str = Field(min_length=1, max_length=96)
    next_step: str = Field(min_length=1, max_length=1000)
    tools: list[str] = Field(max_length=64, description="Exact subset to keep. [] means reasoning only.")

    @field_validator("specialty", "next_step")
    @classmethod
    def meaningful(cls, value):
        if not value.strip():
            raise ValueError("A specialist and concrete next step are required")
        return value.strip()


class Decision(Contract):
    _record_id: str | None = PrivateAttr(default=None)
    action: Literal["tool", "spawn", "complete", "wait", "plan", "help", "revise", "handoff"]
    handoff: SpecialistHandoff | None = None
    summary: str = Field(min_length=1, max_length=2000)
    explanation: str = Field(
        default="",
        max_length=2000,
        description="Brief user-facing explanation of the chosen action and supporting evidence. Summarize the decision, not private internal reasoning.",
    )
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    children: list[ChildSpec] = Field(default_factory=list)
    steps: list[Step] = Field(default_factory=list)
    output: dict[str, Any] | None = None
    evidence: list[str] = Field(
        default_factory=list,
        description="IDs of verified artifacts or completed operations from this root task. Put source URLs in output citations, not in this record-ID list.",
    )
    lessons: list[Lesson] = Field(default_factory=list)
    help_kind: Literal["capability", "permission", "user_input", "external_write", "scope"] = "user_input"
    required_tools: list[str] = Field(default_factory=list, max_length=20)
    progress: ProgressCheckpoint | None = None
    child_task_id: str | None = None
    revised_goal: str | None = Field(default=None, min_length=1, max_length=30000)
    wake_after_seconds: int = Field(default=300, ge=1, le=31536000)

    @model_validator(mode="after")
    def required_fields(self):
        if self.action == "tool" and not self.tool:
            raise ValueError("tool action requires tool")
        if (self.action == "handoff") != (self.handoff is not None):
            raise ValueError("A handoff packet belongs to exactly one handoff action")
        if self.action == "handoff" and (
            self.tool or self.children or self.steps or self.arguments or self.output is not None
            or self.revised_goal or self.child_task_id or len(self.evidence) > 20
        ):
            raise ValueError("Hand off one bounded continuation without other actions")
        if self.action == "spawn" and not self.children:
            raise ValueError("spawn action requires children")
        if self.action == "complete" and self.output is None:
            raise ValueError("complete action requires output")
        if self.action == "plan":
            WorkflowCreate(name="generated", steps=self.steps)
        if self.action == "revise" and (not self.child_task_id or not self.revised_goal):
            raise ValueError("revise requires an existing direct child and its revised outcome")
        return self


class GoalCreate(Contract):
    name: str = Field(min_length=1)
    objective: str = Field(min_length=1, max_length=30000)
    interval_seconds: int | None = Field(default=None, ge=60)
    event_type: str | None = None
    mode: Mode = "hybrid"
    grant_id: str | None = None
    provider_id: str | None = None
    scope: Scope = "private"
    token_budget: int | None = Field(default=None, ge=100)

    @model_validator(mode="after")
    def has_trigger(self):
        if not self.interval_seconds and not self.event_type:
            raise ValueError("A goal requires a schedule or event trigger")
        return self


class CapabilityCreate(Contract):
    name: str = Field(pattern=r"^[a-z][a-z0-9_.-]{2,80}$")
    description: str = Field(min_length=1, max_length=4000)
    kind: Literal["http", "python"]
    input_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    output_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "object"})
    configuration: dict[str, Any]
    scope: Scope = "private"
    test_cases: list[dict[str, Any]] = Field(default_factory=list, max_length=50)

    @model_validator(mode="after")
    def execution_configuration(self):
        required = "code" if self.kind == "python" else "url"
        if not isinstance(self.configuration.get(required), str) or not self.configuration[required].strip():
            raise ValueError(f"{self.kind} capabilities require configuration.{required}")
        return self


# ----------------------------------------------------------------------
# Colony mode: one agent's contribution to the shared comb per turn.
# ----------------------------------------------------------------------

CellKind = Literal["research", "data", "compute", "design"]


class QuestionSpec(Contract):
    text: str = Field(min_length=3, max_length=1000)
    kind: CellKind = Field(
        default="research",
        description="research = find and read sources; data = fetch/query/extract data; compute = run code or calculate; design = decide an approach",
    )
    rationale: str = Field(default="", max_length=600)


class FindingSpec(Contract):
    claim: str = Field(min_length=3, max_length=2000, description="One evidence-backed statement answering the focus question.")
    evidence: list[str] = Field(
        default_factory=list,
        max_length=12,
        description="IDs of completed operations (tool receipts) from this mission that support the claim.",
    )
    citations: list[str] = Field(default_factory=list, max_length=12, description="Source URLs read in this mission.")
    confidence: float = Field(default=0.6, ge=0, le=1)


class Contribution(Contract):
    """Exactly one action an agent takes on the comb in a turn."""

    _record_id: str | None = PrivateAttr(default=None)
    action: Literal["tool", "ask", "report", "propose", "critique", "refine", "rest", "escalate"]
    summary: str = Field(min_length=1, max_length=600, description="Short, user-facing description of this contribution.")
    explanation: str = Field(
        default="",
        max_length=1500,
        description="Brief reason for the choice and the evidence it rests on. Not private internal reasoning.",
    )
    tool: str | None = None
    arguments: dict[str, Any] = Field(default_factory=dict)
    questions: list[QuestionSpec] = Field(default_factory=list, max_length=3)
    findings: list[FindingSpec] = Field(default_factory=list, max_length=4)
    output: dict[str, Any] | None = Field(default=None, description="Complete deliverable matching the mission output schema.")
    evidence: list[str] = Field(default_factory=list, max_length=30)
    builds_on: list[str] = Field(
        default_factory=list, max_length=30, description="IDs of comb cells (findings, candidates) this contribution uses."
    )
    stance: Literal["support", "refute"] | None = None
    severity: Literal["minor", "major", "critical"] = "minor"
    issues: list[str] = Field(default_factory=list, max_length=10)
    lessons: list[Lesson] = Field(default_factory=list, max_length=5)
    help_kind: Literal["capability", "permission", "user_input", "external_write"] = "user_input"
    required_tools: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def required_fields(self):
        if self.action == "tool" and not self.tool:
            raise ValueError("tool action requires tool")
        if self.action == "ask" and not self.questions:
            raise ValueError("ask action requires questions")
        if self.action == "report" and not self.findings:
            raise ValueError("report action requires findings")
        if self.action in {"propose", "refine"} and self.output is None:
            raise ValueError(f"{self.action} action requires output")
        if self.action == "critique" and self.stance is None:
            raise ValueError("critique action requires stance")
        if self.action == "critique" and self.stance == "refute" and not self.issues:
            raise ValueError("a refuting critique must list issues")
        return self
