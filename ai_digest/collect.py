import calendar
import json
import logging
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher

import feedparser
import trafilatura
from dateutil.parser import parse

from .config import Settings
from .models import Article, Source
from .network import Fetcher, canonical, clean, fingerprint

log = logging.getLogger(__name__)


def parse_timestamp(raw: str | None) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        result = parse(raw)
        if result.tzinfo:
            return result.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None
    return None


def publication(entry):
    # Never substitute updated or fetch time for original publication time.
    raw = entry.get("published")
    if not raw:
        return None
    result = parse_timestamp(raw)
    if result is not None:
        return result
    # feedparser normalizes explicit timezone names such as GMT.
    if entry.get("published_parsed") and re.search(r"(?:GMT|UTC|Z|[+-]\d{2}:?\d{2})\s*$", raw):
        return datetime.fromtimestamp(calendar.timegm(entry.published_parsed), timezone.utc)
    return None


def deduplicate(articles, history):
    seen_ids = {h["id"] for h in history}
    seen_fp = {h["fingerprint"] for h in history}
    result = []
    for a in articles:
        if a.id in seen_ids or a.fingerprint in seen_fp:
            continue
        if any(SequenceMatcher(None, a.title.casefold(), b.title.casefold()).ratio() > 0.94
               for b in result):
            continue
        seen_ids.add(a.id)
        seen_fp.add(a.fingerprint)
        result.append(a)
    return result


def balanced(articles, maximum):
    # Round-robin across sources so prolific research feeds do not crowd out companies.
    groups = {}
    for a in sorted(articles, key=lambda x: (x.tier, -(x.heat or 0), -x.published_at.timestamp())):
        groups.setdefault(a.source, []).append(a)
    result = []
    while groups and len(result) < maximum:
        for name in list(groups):
            result.append(groups[name].pop(0))
            if not groups[name]:
                del groups[name]
            if len(result) == maximum:
                break
    return result


def _collect_rss(source: Source, response, settings: Settings, start, end, stats: Counter) -> list[Article]:
    parsed = feedparser.parse(response.content)
    if not parsed.get("version") or (parsed.bozo and not parsed.entries):
        raise ValueError("invalid feed")
    if not parsed.entries:
        raise ValueError("empty feed cannot establish coverage")
    valid_dates = 0
    found = []
    for entry in parsed.entries[:settings.max_entries_per_source]:
        pub = publication(entry)
        if pub is None:
            stats["unknown_date"] += 1
            continue
        valid_dates += 1
        if not start <= pub < end:
            continue
        try:
            url = canonical(entry.link)
        except (ValueError, AttributeError):
            stats["invalid_link"] += 1
            continue
        text = clean(entry.get("summary", ""))
        if entry.get("content"):
            text = clean(entry.content[0].get("value", text))
        if len(text) < 80 or not entry.get("title"):
            stats["insufficient_evidence"] += 1
            continue
        found.append(Article(
            id=fingerprint(url), title=clean(entry.title), url=url,
            source=source.name, tier=source.tier, categories=source.categories,
            lang=source.lang, published_at=pub, fetched_at=datetime.now(timezone.utc),
            evidence=text[:settings.max_evidence_chars], fingerprint=fingerprint(text),
        ))
    if not valid_dates:
        raise ValueError("feed has no trustworthy publication dates")
    log.info("source=%s status=ok entries=%s", source.name, len(parsed.entries))
    return found


def _collect_hn(source: Source, response, settings: Settings, start, end, stats: Counter) -> list[Article]:
    data = json.loads(response.content)
    hits = data.get("hits")
    if not isinstance(hits, list):
        raise ValueError("invalid hn payload")
    valid_dates = 0
    found = []
    for hit in hits[:settings.max_entries_per_source]:
        pub = parse_timestamp(hit.get("created_at"))
        if pub is None:
            stats["unknown_date"] += 1
            continue
        valid_dates += 1
        if not start <= pub < end:
            continue
        points = int(hit.get("points") or 0)
        if points < source.min_score:
            stats["below_heat_threshold"] += 1
            continue
        title = clean(hit.get("title") or "")
        object_id = str(hit.get("objectID") or "").strip()
        raw_url = hit.get("url") or (f"https://news.ycombinator.com/item?id={object_id}" if object_id else "")
        try:
            url = canonical(raw_url)
        except ValueError:
            stats["invalid_link"] += 1
            continue
        comments = int(hit.get("num_comments") or 0)
        story = clean(hit.get("story_text") or "")
        meta = f"Hacker News hot AI discussion ({points} points, {comments} comments): {title}."
        text = f"{meta} {story}".strip() if story else f"{meta} Discussion thread: https://news.ycombinator.com/item?id={object_id}"
        if len(text) < 80 or not title:
            stats["insufficient_evidence"] += 1
            continue
        found.append(Article(
            id=fingerprint(url), title=title, url=url, source=source.name,
            tier=source.tier, categories=source.categories, lang=source.lang,
            heat=points, published_at=pub, fetched_at=datetime.now(timezone.utc),
            evidence=text[:settings.max_evidence_chars], evidence_kind="hn",
            fingerprint=fingerprint(text),
        ))
    if hits and not valid_dates:
        raise ValueError("hn feed has no trustworthy publication dates")
    log.info("source=%s status=ok entries=%s", source.name, len(hits))
    return found


def _collect_hf_papers(source: Source, response, settings: Settings, start, end, stats: Counter) -> list[Article]:
    rows = json.loads(response.content)
    if not isinstance(rows, list):
        raise ValueError("invalid hf_papers payload")
    valid_dates = 0
    found = []
    for row in rows[:settings.max_entries_per_source]:
        paper = row.get("paper") or {}
        pub = parse_timestamp(row.get("publishedAt") or paper.get("publishedAt"))
        if pub is None:
            stats["unknown_date"] += 1
            continue
        valid_dates += 1
        if not start <= pub < end:
            continue
        upvotes = int(paper.get("upvotes") or 0)
        if upvotes < source.min_score:
            stats["below_heat_threshold"] += 1
            continue
        paper_id = str(paper.get("id") or "").strip()
        title = clean(row.get("title") or paper.get("title") or "")
        summary = clean(row.get("summary") or paper.get("summary") or "")
        if not paper_id or not title or len(summary) < 60:
            stats["insufficient_evidence"] += 1
            continue
        url = canonical(f"https://huggingface.co/papers/{paper_id}")
        text = f"Hugging Face Daily Paper ({upvotes} community upvotes, arXiv:{paper_id}). {summary}"
        found.append(Article(
            id=fingerprint(url), title=title, url=url, source=source.name,
            tier=source.tier, categories=source.categories, lang=source.lang,
            heat=upvotes, published_at=pub, fetched_at=datetime.now(timezone.utc),
            evidence=text[:settings.max_evidence_chars], evidence_kind="hf_papers",
            fingerprint=fingerprint(text),
        ))
    if rows and not valid_dates:
        raise ValueError("hf_papers has no trustworthy publication dates")
    log.info("source=%s status=ok entries=%s", source.name, len(rows))
    return found


def _collect_github(source: Source, response, settings: Settings, start, end, stats: Counter) -> list[Article]:
    data = json.loads(response.content)
    repos = data.get("items")
    if not isinstance(repos, list):
        raise ValueError("invalid github payload")
    valid_dates = 0
    found = []
    for repo in repos[:settings.max_entries_per_source]:
        pub = parse_timestamp(repo.get("pushed_at") or repo.get("created_at"))
        if pub is None:
            stats["unknown_date"] += 1
            continue
        valid_dates += 1
        if not start <= pub < end:
            continue
        stars = int(repo.get("stargazers_count") or 0)
        if stars < source.min_score:
            stats["below_heat_threshold"] += 1
            continue
        name = clean(repo.get("full_name") or "")
        desc = clean(repo.get("description") or "")
        try:
            url = canonical(repo.get("html_url") or "")
        except ValueError:
            stats["invalid_link"] += 1
            continue
        topics = ", ".join(repo.get("topics") or [])
        created = str(repo.get("created_at") or "")[:10]
        language = repo.get("language") or "Unknown"
        text = (f"GitHub trending AI repository {name} ({stars} stars, language: {language}, "
                f"created: {created}). Description: {desc}."
                + (f" Topics: {topics}." if topics else ""))
        if not name or len(text) < 80:
            stats["insufficient_evidence"] += 1
            continue
        found.append(Article(
            id=fingerprint(url), title=f"{name}: {desc}" if desc else name, url=url,
            source=source.name, tier=source.tier, categories=source.categories,
            lang=source.lang, heat=stars, published_at=pub, fetched_at=datetime.now(timezone.utc),
            evidence=text[:settings.max_evidence_chars], evidence_kind="github",
            fingerprint=fingerprint(text),
        ))
    if repos and not valid_dates:
        raise ValueError("github has no trustworthy timestamps")
    log.info("source=%s status=ok entries=%s", source.name, len(repos))
    return found


def _resolve_source_url(source: Source, start: datetime) -> str:
    url = str(source.url)
    since_7d = (start - timedelta(days=7)).date().isoformat()
    since_1d = start.date().isoformat()
    return url.replace("__SINCE_7D__", since_7d).replace("__SINCE_1D__", since_1d)


def collect(settings: Settings, start, end, history):
    fetch = Fetcher(settings.user_agent)
    articles, warnings = [], []
    successes = 0
    required_failed = False
    stats = Counter()
    active_sources = [s for s in settings.sources if s.enabled]
    try:
        for source in active_sources:
            try:
                response = fetch.get(_resolve_source_url(source, start))
                if source.kind in {"rss", "arxiv"}:
                    batch = _collect_rss(source, response, settings, start, end, stats)
                elif source.kind == "hn":
                    batch = _collect_hn(source, response, settings, start, end, stats)
                elif source.kind == "hf_papers":
                    batch = _collect_hf_papers(source, response, settings, start, end, stats)
                elif source.kind == "github":
                    batch = _collect_github(source, response, settings, start, end, stats)
                else:
                    raise ValueError(f"unsupported source kind {source.kind}")
                articles.extend(batch)
                successes += 1
            except Exception as exc:
                required_failed |= source.required
                warnings.append(f"来源 {source.name} 获取不完整（{type(exc).__name__}）")
                log.warning("source=%s status=failed error=%s", source.name, type(exc).__name__)
        candidates = balanced(deduplicate(articles, history), settings.max_candidates)
        if settings.fetch_article_body:
            for a in candidates:
                if a.evidence_kind in {"hf_papers", "github"}:
                    continue
                try:
                    body = trafilatura.extract(fetch.get(str(a.url)).text, include_comments=False)
                    if body and len(body) > len(a.evidence):
                        a.evidence = clean(body)[:settings.max_evidence_chars]
                        a.evidence_kind = "article"
                        a.fingerprint = fingerprint(a.evidence)
                except Exception:
                    stats["feed_evidence_fallback"] += 1
        candidates = deduplicate(candidates, history)
    finally:
        fetch.close()
    if stats["unknown_date"]:
        warnings.append(f"已排除{stats['unknown_date']}条发布日期无法确认的内容。")
    log.info("collection sources_ok=%d/%d candidates=%d stats=%s",
             successes, len(active_sources), len(candidates), dict(stats))
    healthy = successes / len(active_sources) >= settings.min_source_success_ratio and not required_failed
    return candidates, warnings, healthy
