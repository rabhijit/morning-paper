from __future__ import annotations

import asyncio
import calendar
import html
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

import feedparser
import httpx

from src.config import FeedConfig, SectionConfig

USER_AGENT = (
    "MorningPaper/1.0 (+https://github.com/personal-morning-paper; RSS reader)"
)
HTML_TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")


@dataclass
class RawArticle:
    id: str
    section_key: str
    source: str
    title: str
    url: str
    published_at: str
    snippet: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass
class FeedStatus:
    section_key: str
    name: str
    url: str
    ok: bool
    kept_items: int
    total_items: int
    error: str | None = None


def _clean_text(value: str | None, max_len: int = 450) -> str:
    if not value:
        return ""
    text = HTML_TAG_RE.sub(" ", value)
    text = html.unescape(text)
    text = WHITESPACE_RE.sub(" ", text).strip()
    if len(text) > max_len:
        text = text[: max_len - 1].rsplit(" ", 1)[0] + "…"
    return text


def _parse_entry_time(entry: dict) -> datetime | None:
    for field in ("published_parsed", "updated_parsed"):
        parsed = entry.get(field)
        if parsed:
            try:
                ts = calendar.timegm(parsed)
                return datetime.fromtimestamp(ts, tz=timezone.utc)
            except (TypeError, ValueError, OverflowError):
                continue
    return None


async def _fetch_single_feed(
    client: httpx.AsyncClient,
    section_key: str,
    feed: FeedConfig,
    cutoff: datetime,
    max_per_feed: int,
) -> tuple[list[RawArticle], FeedStatus]:
    last_exc: Exception | None = None
    resp: httpx.Response | None = None
    for attempt in range(2):
        try:
            resp = await client.get(feed.url, follow_redirects=True)
            resp.raise_for_status()
            break
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                await asyncio.sleep(1.0)
                continue
    if resp is None or resp.status_code >= 400:
        return (
            [],
            FeedStatus(
                section_key=section_key,
                name=feed.name,
                url=feed.url,
                ok=False,
                kept_items=0,
                total_items=0,
                error=str(last_exc),
            ),
        )
    parsed = feedparser.parse(resp.text)

    entries = parsed.entries or []
    articles: list[RawArticle] = []
    undated_count = 0

    for entry in entries:
        title = _clean_text(entry.get("title"), max_len=240)
        url = (entry.get("link") or "").strip()
        if not title or not url:
            continue

        published_dt = _parse_entry_time(entry)
        if published_dt is not None:
            if published_dt < cutoff:
                continue
            published_str = published_dt.isoformat()
        else:
            if undated_count >= 8:
                continue
            undated_count += 1
            published_str = ""

        summary = entry.get("summary") or entry.get("description") or ""
        if not summary and entry.get("content"):
            summary = entry["content"][0].get("value", "")

        articles.append(
            RawArticle(
                id="",  # assigned after section deduplication
                section_key=section_key,
                source=feed.name,
                title=title,
                url=url,
                published_at=published_str,
                snippet=_clean_text(summary, max_len=420),
            )
        )
        if len(articles) >= max_per_feed:
            break

    status = FeedStatus(
        section_key=section_key,
        name=feed.name,
        url=feed.url,
        ok=len(entries) > 0,
        kept_items=len(articles),
        total_items=len(entries),
        error=None if entries else "Feed returned 0 entries",
    )
    return articles, status


async def fetch_all_sections_async(
    sections: list[SectionConfig],
    lookback_hours: int = 28,
    max_per_feed: int = 25,
) -> tuple[dict[str, list[RawArticle]], list[FeedStatus]]:
    cutoff = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/rss+xml, application/atom+xml, application/xml, text/xml, */*"}

    async with httpx.AsyncClient(headers=headers, timeout=15.0) as client:
        tasks = [
            _fetch_single_feed(client, section.key, feed, cutoff, max_per_feed)
            for section in sections
            for feed in section.feeds
        ]
        results = await asyncio.gather(*tasks)

    by_section: dict[str, list[RawArticle]] = {s.key: [] for s in sections}
    seen_urls: dict[str, set[str]] = {s.key: set() for s in sections}
    statuses: list[FeedStatus] = []

    for articles, status in results:
        statuses.append(status)
        sec_key = status.section_key
        for art in articles:
            norm_url = art.url.split("?")[0].rstrip("/")
            if norm_url in seen_urls[sec_key]:
                continue
            seen_urls[sec_key].add(norm_url)
            by_section[sec_key].append(art)

    # Sort each section newest-first and assign compact IDs (e.g. us_national-1)
    for sec_key, items in by_section.items():
        items.sort(key=lambda a: a.published_at, reverse=True)
        for idx, art in enumerate(items, start=1):
            art.id = f"{sec_key}-{idx}"

    return by_section, statuses


def fetch_all_sections(
    sections: list[SectionConfig],
    lookback_hours: int = 28,
    max_per_feed: int = 25,
) -> tuple[dict[str, list[RawArticle]], list[FeedStatus]]:
    return asyncio.run(
        fetch_all_sections_async(
            sections=sections,
            lookback_hours=lookback_hours,
            max_per_feed=max_per_feed,
        )
    )
