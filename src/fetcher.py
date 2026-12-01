"""RSS/Atom news fetcher with deduplication and time-window filtering."""

from __future__ import annotations

import email.utils
import html
import logging
import re
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from .config import AppConfig, CategoryConfig, FeedSource

logger = logging.getLogger(__name__)

USER_AGENT = (
    "Mozilla/5.0 (compatible; MuskJensenDailyNewsBot/1.0; "
    "+https://github.com/xuebinxu0724-arch/musk-jensen-daily-news)"
)

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WHITESPACE_RE = re.compile(r"\s+")
_TITLE_NORM_RE = re.compile(r"[^a-z0-9\u4e00-\u9fff]+")


@dataclass
class NewsItem:
    category_id: str
    category_name: str
    tag: str
    title: str
    link: str
    source: str
    published: datetime | None
    snippet: str

    def published_local_str(self, tz: timezone) -> str:
        if not self.published:
            return "未知时间"
        return self.published.astimezone(tz).strftime("%Y-%m-%d %H:%M")


def strip_html(raw: str) -> str:
    if not raw:
        return ""
    text = html.unescape(raw)
    text = _HTML_TAG_RE.sub(" ", text)
    text = _WHITESPACE_RE.sub(" ", text).strip()
    return text


def normalize_title(title: str) -> str:
    # Google News titles often end with " - Source Name"; strip trailing source for dedup.
    core = title.rsplit(" - ", 1)[0] if " - " in title else title
    return _TITLE_NORM_RE.sub("", core.lower())


def parse_datetime(value: str) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    try:
        dt = email.utils.parsedate_to_datetime(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (TypeError, ValueError):
        pass

    # ISO-8601 fallback (Atom feeds)
    try:
        iso_text = text.replace("Z", "+00:00")
        dt = datetime.fromisoformat(iso_text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def _local_name(tag: str) -> str:
    if "}" in tag:
        return tag.rsplit("}", 1)[1]
    return tag


def _find_child_text(elem: ET.Element, names: tuple[str, ...]) -> str:
    for child in elem:
        if _local_name(child.tag) in names and child.text:
            return child.text.strip()
    return ""


def parse_feed_xml(
    xml_bytes: bytes,
    category: CategoryConfig,
    feed: FeedSource,
) -> list[NewsItem]:
    root = ET.fromstring(xml_bytes)
    items: list[NewsItem] = []

    root_name = _local_name(root.tag).lower()
    if root_name == "feed":
        # Atom feed
        for entry in root:
            if _local_name(entry.tag).lower() != "entry":
                continue
            title = strip_html(_find_child_text(entry, ("title",)))
            link = ""
            for child in entry:
                if _local_name(child.tag).lower() == "link":
                    href = child.attrib.get("href", "").strip()
                    if href:
                        link = href
                        break
            if not title or not link:
                continue
            pub_raw = _find_child_text(entry, ("published", "updated"))
            snippet = strip_html(_find_child_text(entry, ("summary", "content")))[:280]
            source = _find_child_text(entry, ("source",)) or feed.label
            items.append(
                NewsItem(
                    category_id=category.id,
                    category_name=category.name,
                    tag=feed.tag,
                    title=title,
                    link=link,
                    source=source,
                    published=parse_datetime(pub_raw),
                    snippet=snippet,
                )
            )
        return items

    # RSS 2.0 / RDF
    channel = None
    for child in root:
        if _local_name(child.tag).lower() == "channel":
            channel = child
            break
    container = channel if channel is not None else root

    for elem in container:
        if _local_name(elem.tag).lower() != "item":
            continue
        raw_title = strip_html(_find_child_text(elem, ("title",)))
        link = _find_child_text(elem, ("link",))
        if not raw_title or not link:
            continue

        source = strip_html(_find_child_text(elem, ("source",)))
        title = raw_title
        if not source and " - " in raw_title:
            maybe_title, maybe_source = raw_title.rsplit(" - ", 1)
            if 1 <= len(maybe_source) <= 60:
                title = maybe_title.strip()
                source = maybe_source.strip()
        elif source and raw_title.endswith(f" - {source}"):
            title = raw_title[: -(len(source) + 3)].strip()

        if not source:
            source = feed.label

        pub_raw = _find_child_text(elem, ("pubDate", "date", "published"))
        snippet = strip_html(_find_child_text(elem, ("description", "summary")))[:280]

        items.append(
            NewsItem(
                category_id=category.id,
                category_name=category.name,
                tag=feed.tag,
                title=title,
                link=link,
                source=source,
                published=parse_datetime(pub_raw),
                snippet=snippet,
            )
        )
    return items


def fetch_url(url: str, timeout: int = 20, retries: int = 2) -> bytes:
    last_err: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(
            url,
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            last_err = exc
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
    assert last_err is not None
    raise last_err


def deduplicate_items(items: list[NewsItem]) -> list[NewsItem]:
    seen_titles: set[str] = set()
    seen_links: set[str] = set()
    unique: list[NewsItem] = []

    # Sort newest first before dedup so the freshest copy wins
    epoch = datetime(1970, 1, 1, tzinfo=timezone.utc)
    sorted_items = sorted(items, key=lambda x: x.published or epoch, reverse=True)

    for item in sorted_items:
        norm_title = normalize_title(item.title)
        if not norm_title:
            continue
        if norm_title in seen_titles or item.link in seen_links:
            continue
        seen_titles.add(norm_title)
        seen_links.add(item.link)
        unique.append(item)
    return unique


def filter_recent_items(
    items: list[NewsItem],
    now_utc: datetime,
    lookback_hours: int,
    max_items: int,
    min_fallback: int,
) -> list[NewsItem]:
    cutoff = now_utc - timedelta(hours=lookback_hours)
    recent = [i for i in items if i.published is None or i.published >= cutoff]
    if len(recent) >= min_fallback:
        return recent[:max_items]
    # Fallback to freshest available items on quiet news days
    return items[:max_items]


def fetch_all_news(
    config: AppConfig,
    now_utc: datetime | None = None,
) -> dict[str, list[NewsItem]]:
    now = now_utc or datetime.now(timezone.utc)
    results: dict[str, list[NewsItem]] = {}

    for category in config.categories:
        cat_items: list[NewsItem] = []
        for feed in category.feeds:
            try:
                xml_bytes = fetch_url(feed.url)
                parsed = parse_feed_xml(xml_bytes, category, feed)
                logger.info(
                    "Fetched %d items from [%s] %s",
                    len(parsed),
                    category.id,
                    feed.label,
                )
                cat_items.extend(parsed)
            except Exception as exc:  # noqa: BLE001
                logger.warning("Failed to fetch feed %s (%s): %s", feed.label, feed.url, exc)

        deduped = deduplicate_items(cat_items)
        filtered = filter_recent_items(
            deduped,
            now_utc=now,
            lookback_hours=config.lookback_hours,
            max_items=config.max_items_per_category,
            min_fallback=config.min_items_fallback,
        )
        results[category.id] = filtered
        logger.info(
            "Category [%s]: %d raw -> %d deduped -> %d selected",
            category.id,
            len(cat_items),
            len(deduped),
            len(filtered),
        )

    return results
