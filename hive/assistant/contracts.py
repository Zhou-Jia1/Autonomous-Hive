"""Validated public commands for native assistants."""

from typing import Literal

from pydantic import Field, field_validator

from hive.models import Contract


class ModelRoute(Contract):
    provider_id: str = Field(min_length=1, max_length=200)
    api_format: Literal["openai", "openai-responses", "anthropic"] = "openai"
    fallback_provider_ids: list[str] = Field(default_factory=list, max_length=1000)
    reasoning_effort: Literal["minimal", "low", "medium", "high", "xhigh"] | None = None


class AssistantCreate(Contract):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=2000)
    instructions: str = Field(default="根据用户授权完成工作，使用证据说明结果。", max_length=30000)
    provider_id: str = Field(min_length=1, max_length=200)
    grant_id: str = Field(min_length=1, max_length=200)
    tools: list[str] = Field(default_factory=list, max_length=500)
    scope: Literal["private", "team"] = "private"
    api_format: Literal["openai", "openai-responses", "anthropic"] = "openai"
    fallback_provider_ids: list[str] = Field(default_factory=list, max_length=1000)
    model_routes: dict[str, ModelRoute] = Field(default_factory=dict)
    enabled: bool = True
    favorite: bool = False

    @field_validator("name")
    @classmethod
    def name_not_blank(cls, value):
        if not value.strip():
            raise ValueError("助理名称不能为空。")
        return value.strip()

    @field_validator("model_routes")
    @classmethod
    def valid_scenarios(cls, value):
        if set(value) - {"chat", "review", "task", "routine", "coding"}:
            raise ValueError("模型场景名称无效。")
        if any(route.fallback_provider_ids for key, route in value.items() if key != "chat"):
            raise ValueError("当前备用连接切换用于流式对话；后台场景请配置明确的主连接。")
        return value


class AssistantUpdate(Contract):
    version: int = Field(ge=1, strict=True)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    instructions: str | None = Field(default=None, max_length=30000)
    provider_id: str | None = None
    grant_id: str | None = None
    tools: list[str] | None = Field(default=None, max_length=500)
    scope: Literal["private", "team"] | None = None
    api_format: Literal["openai", "openai-responses", "anthropic"] | None = None
    fallback_provider_ids: list[str] | None = Field(default=None, max_length=1000)
    model_routes: dict[str, ModelRoute] | None = None
    enabled: bool | None = None
    favorite: bool | None = None


class SessionCreate(Contract):
    assistant_id: str = Field(min_length=1)
    title: str = Field(default="新会话", min_length=1, max_length=200)
    assignment_id: str | None = None
    provider_id: str | None = None
    grant_id: str | None = None


class AttachmentRef(Contract):
    id: str = Field(min_length=1)
    task_id: str | None = None


class TurnCreate(Contract):
    content: str = Field(min_length=1, max_length=100000)
    mode: Literal["chat", "task", "coding"] = "chat"
    repository_id: str | None = None
    attachments: list[AttachmentRef] = Field(default_factory=list, max_length=100)

    @field_validator("content")
    @classmethod
    def content_not_blank(cls, value):
        if not value.strip():
            raise ValueError("消息不能为空。")
        return value


class StopTurn(Contract):
    reason: str = Field(default="用户停止当前回复", max_length=1000)
    stop_task: bool = False
