import json
import os
from pathlib import Path

from pydantic import BaseModel, Field, model_validator

from .models import Source


class Settings(BaseModel):
    sources: list[Source] = Field(min_length=1)
    max_entries_per_source: int = Field(default=100, ge=1, le=300)
    max_candidates: int = Field(default=48, ge=8, le=80)
    max_evidence_chars: int = Field(default=2200, ge=500, le=4000)
    min_source_success_ratio: float = Field(default=0.6, gt=0, le=1)
    fetch_article_body: bool = True
    user_agent: str = "AIFrontierDigest/0.1"

    @model_validator(mode="after")
    def active_sources(self):
        if not any(s.enabled for s in self.sources):
            raise ValueError("至少启用一个来源")
        if any(s.required and not s.enabled for s in self.sources):
            raise ValueError("关键来源不能被禁用")
        return self

    @classmethod
    def read(cls, path: Path):
        return cls.model_validate(json.loads(path.read_text(encoding="utf-8")))


def required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise ValueError(f"缺少环境变量 {name}")
    return value
