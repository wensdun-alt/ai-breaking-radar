from datetime import datetime, timedelta
import re
from typing import Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, HttpUrl, field_validator, model_validator

TZ = ZoneInfo("Asia/Shanghai")
Category = Literal["算力", "算法", "数据", "应用", "公司"]


def window(now: datetime, day: str | None = None) -> tuple[datetime, datetime]:
    local = now.astimezone(TZ)
    if day:
        end = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=TZ, hour=8)
    else:
        end = local.replace(hour=8, minute=0, second=0, microsecond=0)
        if local < end:
            end -= timedelta(days=1)
    return end - timedelta(days=1), end


class Source(BaseModel):
    name: str
    url: HttpUrl
    kind: Literal["rss", "arxiv", "hn", "hf_papers", "github"] = "rss"
    tier: int = Field(default=1, ge=1, le=3)
    categories: list[Category]
    lang: Literal["en", "zh"] = "en"
    min_score: int = Field(default=0, ge=0)
    required: bool = False
    enabled: bool = True


class Article(BaseModel):
    id: str
    title: str
    url: HttpUrl
    source: str
    tier: int
    categories: list[Category]
    lang: Literal["en", "zh"] = "en"
    heat: int | None = None
    published_at: datetime
    fetched_at: datetime
    evidence: str
    evidence_kind: str = "feed"
    fingerprint: str


class Item(BaseModel):
    article_id: str
    category: Category
    importance: int = Field(ge=1, le=5)
    event_key: str = Field(min_length=4, max_length=160, pattern=r"^[a-z0-9][a-z0-9._:-]+$")
    fact: str = Field(min_length=20, max_length=120)
    analysis: str = Field(min_length=15, max_length=100)
    evidence_quote: str = Field(min_length=12, max_length=300)
    is_update: bool = False
    new_development: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def lengths(self):
        count = len(self.fact) + len(self.analysis)
        if not 100 <= count <= 150:
            raise ValueError("每条事实与分析总长度必须为100到150字（含标点）")
        if len(re.findall(r"[\u4e00-\u9fff]", self.fact + self.analysis)) < 60:
            raise ValueError("新闻说明必须使用中文")
        if self.is_update and not self.new_development.strip():
            raise ValueError("旧事件更新必须说明实质新增")
        return self


class Analysis(BaseModel):
    items: list[Item] = Field(max_length=8)
    observation: str = Field(min_length=100, max_length=200)
    business: str = Field(min_length=10, max_length=100)

    @field_validator("items")
    @classmethod
    def unique(cls, items):
        if len({i.article_id for i in items}) != len(items):
            raise ValueError("重复新闻")
        if len({i.event_key.casefold() for i in items}) != len(items):
            raise ValueError("重复事件")
        return items


Platform = Literal["x", "xiaohongshu", "douyin", "wechat", "jike"]


class AccountDraft(BaseModel):
    account_id: str = Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]+$")
    account_name: str = Field(min_length=2, max_length=60)
    platform: Platform
    style_ids: list[str] = Field(default_factory=list)
    titles: list[str] = Field(min_length=1, max_length=3)
    hook: str = Field(min_length=8, max_length=300)
    body: str = Field(min_length=40, max_length=3500)
    hashtags: list[str] = Field(default_factory=list, max_length=12)
    cta: str = Field(default="", max_length=240)
    source_article_ids: list[str] = Field(default_factory=list)


class BreakingAlert(BaseModel):
    article_id: str
    category: Category
    shock_score: int = Field(ge=4, le=5)
    event_key: str = Field(min_length=4, max_length=160, pattern=r"^[a-z0-9][a-z0-9._:-]+$")
    headline: str = Field(min_length=8, max_length=60)
    fact: str = Field(min_length=20, max_length=220)
    why_shocking: str = Field(min_length=15, max_length=180)
    evidence_quote: str = Field(min_length=12, max_length=300)
    xhs_titles: list[str] = Field(min_length=1, max_length=3)
    xhs_angle: str = Field(min_length=12, max_length=220)
    x_hook: str = Field(min_length=12, max_length=260)
    style_ids: list[str] = Field(default_factory=list)
    is_update: bool = False
    new_development: str = Field(default="", max_length=200)

    @model_validator(mode="after")
    def check_update(self):
        if self.is_update and not self.new_development.strip():
            raise ValueError("旧事件更新必须提供实质新增原文")
        return self


class Report(BaseModel):
    date: str
    start: datetime
    end: datetime
    observation: str
    business: str
    items: list[Item]
    articles: dict[str, Article]
    warnings: list[str] = Field(default_factory=list)
    demo: bool = False
    drafts: list[AccountDraft] = Field(default_factory=list)
