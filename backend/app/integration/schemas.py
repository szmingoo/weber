from __future__ import annotations

from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator


class ScenarioStep(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex, pattern=r"^[A-Za-z0-9_-]{1,64}$")
    case_id: int = Field(ge=1)
    enabled: bool = True


class ScenarioIn(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    description: str = Field(default="", max_length=2000)
    group_name: str = Field(default="", max_length=128)
    priority: Literal["P0", "P1", "P2", "P3"] = "P1"
    variables: dict = Field(default_factory=dict)
    steps: list[ScenarioStep] = Field(default_factory=list, max_length=100)
    version: int | None = Field(default=None, ge=1)

    @field_validator("name")
    @classmethod
    def nonempty_name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("请输入场景用例名称")
        return value.strip()

    @field_validator("group_name")
    @classmethod
    def normalize_group(cls, value: str) -> str:
        return "/".join(part.strip() for part in value.split("/") if part.strip())

    @field_validator("variables")
    @classmethod
    def validate_variables(cls, value: dict) -> dict:
        import json
        import re
        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key) or key in {"steps", "inputs", "variables"} for key in value):
            raise ValueError("场景变量名仅支持字母、数字、下划线，且不能使用保留名称")
        if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 65536:
            raise ValueError("场景变量不能超过 64 KB")
        return value

    @model_validator(mode="after")
    def unique_step_ids(self):
        if len({step.id for step in self.steps}) != len(self.steps):
            raise ValueError("步骤标识不能重复")
        return self
