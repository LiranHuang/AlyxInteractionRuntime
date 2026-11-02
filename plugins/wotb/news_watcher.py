from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import FrameworkBridge
from alyx_interaction_runtime.app.config_service import get_state_root

PROJECT_ROOT = Path(__file__).resolve().parents[2]
STATE_PATH = get_state_root() / 'wotb_news_watch.json'
STATE_LOCK_PATH = get_state_root() / 'wotb_news_watch.lock'
DEFAULT_FEED_URL = 'https://wotblitz.com/en/news/'
DEFAULT_BASE_URL = 'https://wotblitz.com'
DEFAULT_COMMUNITY_SOURCES = [
    {'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'},
    {'id': 'wotblitzgoose_youtube', 'url': 'https://www.youtube.com/@WotBlitzGoose/posts', 'label': 'WoTBlitzGoose YouTube 社区动态'},
]
DEFAULT_TARGET_GROUPS = ['111840729', '894271601']
USER_AGENT = 'AlyxInteractionRuntime-WoTBlitz-NewsWatcher/1.0 (+https://wotblitz.com/en/news/)'
NEWS_REVIEW_COMPLETION_OPERATION = 'wotb_news_review.complete.v1'
_LOCK = threading.RLock()
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('wotb_framework_bridge_not_configured')
    return _FRAMEWORK_BRIDGE


def send_group_text(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """Test seam whose production implementation is exclusively the bridge."""
    return _bridge().send_group_text(*args, **kwargs)


class _BridgeSnowLumaClient:
    def set_essence_msg(self, message_id: str) -> dict[str, Any]:
        return _bridge().mark_group_essence(message_id)


def get_snowluma_client() -> _BridgeSnowLumaClient:
    """Test seam whose production implementation is exclusively the bridge."""
    return _BridgeSnowLumaClient()


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.hrefs: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() in {'p', 'br', 'li', 'h1', 'h2', 'h3', 'blockquote'}:
            self.parts.append('\n')
        if tag.lower() == 'a':
            href = ''
            for key, value in attrs:
                if str(key or '').lower() == 'href':
                    href = str(value or '').strip()
                    break
            if href:
                self.hrefs.append(href)

    def handle_data(self, data: str) -> None:
        text = html.unescape(str(data or '')).strip()
        if text:
            self.parts.append(text)

    def text(self) -> str:
        raw = ' '.join(self.parts)
        raw = re.sub(r'[ \t\r\f\v]+', ' ', raw)
        raw = re.sub(r'\s*\n\s*', '\n', raw)
        raw = re.sub(r'\n{3,}', '\n\n', raw)
        return raw.strip()


def _read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if data is not None else default
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + '.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(path)


def _cfg() -> dict[str, Any]:
    raw = _bridge().feature_config('wotb_news')
    cfg = raw if isinstance(raw, dict) else {}
    return {
        'enabled': bool(cfg.get('enabled', True)),
        'feed_url': str(cfg.get('feed_url') or DEFAULT_FEED_URL).strip(),
        'base_url': str(cfg.get('base_url') or DEFAULT_BASE_URL).strip().rstrip('/'),
        'official_article_urls': _official_article_urls(cfg.get('official_article_urls')),
        'community_enabled': bool(cfg.get('community_enabled', True)),
        'community_sources': _community_sources(cfg.get('community_sources')),
        'target_group_ids': [str(x).strip() for x in (cfg.get('target_group_ids') if isinstance(cfg.get('target_group_ids'), list) else DEFAULT_TARGET_GROUPS) if str(x).strip()],
        'min_confidence': float(cfg.get('min_confidence') or 0.75),
        'max_new_items_per_run': max(1, int(cfg.get('max_new_items_per_run') or 1)),
        'only_publish_date_today': bool(cfg.get('only_publish_date_today', True)),
        'poll_interval_seconds': max(60, int(cfg.get('poll_interval_seconds') or 300)),
        'initial_delay_seconds': max(0, int(cfg.get('initial_delay_seconds') or 30)),
        'state_path': _resolve_path(str(cfg.get('state_path') or ''), STATE_PATH),
    }


def _resolve_path(raw: str, default_path: Path) -> Path:
    value = str(raw or '').strip()
    if not value:
        return default_path
    path = Path(value)
    if not path.is_absolute():
        path = _bridge().project_root / value
    return path


def _official_article_urls(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    out: list[str] = []
    for item in raw:
        url = str(item or '').strip()
        if url and url not in out:
            out.append(url)
    return out


def _community_sources(raw: Any) -> list[dict[str, str]]:
    values = raw if isinstance(raw, list) else DEFAULT_COMMUNITY_SOURCES
    out: list[dict[str, str]] = []
    for idx, item in enumerate(values):
        if isinstance(item, str):
            url = item.strip()
            source_id = re.sub(r'[^0-9a-z]+', '-', url.casefold()).strip('-') or f'source-{idx + 1}'
            label = url
        elif isinstance(item, dict):
            url = str(item.get('url') or '').strip()
            source_id = str(item.get('id') or '').strip()
            label = str(item.get('label') or '').strip()
            if not source_id:
                source_id = re.sub(r'[^0-9a-z]+', '-', url.casefold()).strip('-') or f'source-{idx + 1}'
            if not label:
                label = url
        else:
            continue
        if url:
            out.append({'id': source_id, 'url': url, 'label': label})
    return out


def _fetch_url(url: str, *, timeout: int = 20) -> str:
    req = urllib.request.Request(str(url), headers={'User-Agent': USER_AGENT, 'Accept-Language': 'en-US,en;q=0.9'})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode('utf-8', 'ignore')


def _extract_js_object(html_text: str, marker: str = 'var context = ') -> dict[str, Any]:
    text = str(html_text or '')
    start = text.find(marker)
    if start < 0:
        return {}
    idx = text.find('{', start + len(marker))
    if idx < 0:
        return {}
    depth = 0
    in_string = False
    escape = False
    for pos in range(idx, len(text)):
        ch = text[pos]
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    data = json.loads(text[idx:pos + 1])
                    return data if isinstance(data, dict) else {}
                except Exception:
                    return {}
    return {}


def _article_url(base_url: str, page: dict[str, Any]) -> str:
    category = page.get('category') if isinstance(page.get('category'), dict) else {}
    cat = str(category.get('slug') or 'common').strip('/ ') or 'common'
    slug = str(page.get('slug') or '').strip('/ ')
    if not slug:
        return ''
    return f'{base_url}/en/news/{cat}/{slug}/'


def _configured_article_item(page_html: str, *, url: str) -> dict[str, Any]:
    ctx = _extract_js_object(page_html)
    page = ctx.get('news_page') if isinstance(ctx.get('news_page'), dict) else {}
    if not page:
        return {}
    category = page.get('category') if isinstance(page.get('category'), dict) else {}
    translation = page.get('translation') if isinstance(page.get('translation'), dict) else {}
    slug = str(page.get('slug') or '').strip('/ ')
    if not slug:
        return {}
    content_html = str(page.get('content') or '')
    parser = _TextExtractor()
    parser.feed(content_html)
    links: list[str] = []
    for href in parser.hrefs:
        value = href.strip()
        if value.startswith('/'):
            value = DEFAULT_BASE_URL + value
        if value and value not in links:
            links.append(value)
    cat = str(category.get('slug') or 'common').strip('/ ') or 'common'
    return {
        'id': f'configured:{cat}:{slug}',
        'source': 'wotblitz_news',
        'source_label': 'WoT Blitz 官网配置公告',
        'url': str(url or '').strip(),
        'title': str(translation.get('title') or page.get('name') or '').strip(),
        'description': str(translation.get('description') or '').strip(),
        'category': str(category.get('title') or category.get('slug') or '').strip(),
        'category_slug': cat,
        'published_at': str(page.get('publication_start_at') or '').strip(),
        'image': str(((page.get('images') if isinstance(page.get('images'), dict) else {}).get('big')) or '').strip(),
        'body': parser.text()[:6000],
        'links': links[:12],
    }


def _extract_feed_items(feed_html: str, *, base_url: str) -> list[dict[str, Any]]:
    ctx = _extract_js_object(feed_html)
    grid = ctx.get('grid') if isinstance(ctx.get('grid'), dict) else {}
    widgets = grid.get('widgets') if isinstance(grid.get('widgets'), list) else []
    out: list[dict[str, Any]] = []
    for widget in widgets:
        if not isinstance(widget, dict):
            continue
        page = widget.get('page') if isinstance(widget.get('page'), dict) else {}
        if not page:
            continue
        translation = page.get('translation') if isinstance(page.get('translation'), dict) else {}
        category = page.get('category') if isinstance(page.get('category'), dict) else {}
        url = _article_url(base_url, page)
        slug = str(page.get('slug') or '').strip()
        if not slug or not url:
            continue
        out.append({
            'id': f"{str(category.get('slug') or 'common')}:{slug}",
            'source': 'wotblitz_news',
            'source_label': 'WoT Blitz 官网 News/Feed',
            'url': url,
            'title': str(translation.get('title') or page.get('name') or '').strip(),
            'description': str(translation.get('description') or '').strip(),
            'category': str(category.get('title') or category.get('slug') or '').strip(),
            'category_slug': str(category.get('slug') or '').strip(),
            'published_at': str(page.get('publication_start_at') or '').strip(),
            'image': str(((page.get('images') if isinstance(page.get('images'), dict) else {}).get('big')) or '').strip(),
        })
    return out


def _plain_text_from_htmlish(raw: str) -> str:
    parser = _TextExtractor()
    parser.feed(str(raw or ''))
    text = parser.text()
    if text:
        return text
    text = html.unescape(str(raw or ''))
    text = re.sub(r'<[^>]+>', ' ', text)
    text = re.sub(r'\s+', ' ', text)
    return text.strip()


def _telegram_message_blocks(page_html: str) -> list[str]:
    text = str(page_html or '')
    return re.findall(r'<div class="tgme_widget_message_wrap\b.*?(?=<div class="tgme_widget_message_wrap\b|</main>|$)', text, flags=re.S)


def _community_message_title(body: str) -> str:
    for line in str(body or '').splitlines():
        text = re.sub(r'\s+', ' ', line).strip(' -')
        if text:
            return _bridge().preview_text(text, 120)
    return 'WoT Blitz 社区爆料'


def _is_wotb_community_text(text: str) -> bool:
    haystack = str(text or '').casefold()
    return any(token in haystack for token in ('wot_blitz', 'wot blitz', 'world of tanks blitz', 'tanks blitz', 'type 5 heavy', 'o-ho', 'reforged', 'xm-66f', 'obj 777', 'alpha predator', 'free xp'))


def _extract_community_items(page_html: str, source: dict[str, str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    source_id = str(source.get('id') or 'community').strip()
    source_label = str(source.get('label') or source.get('url') or '社区爆料源').strip()
    for block in _telegram_message_blocks(page_html):
        post_match = re.search(r'\bdata-post="([^"]+)"', block)
        date_match = re.search(r'<time\b[^>]*\bdatetime="([^"]+)"', block)
        text_match = re.search(r'<div class="tgme_widget_message_text\b[^>]*>(.*?)</div>', block, flags=re.S)
        if not post_match or not date_match or not text_match:
            continue
        post = html.unescape(post_match.group(1)).strip()
        body = _plain_text_from_htmlish(text_match.group(1))[:6000]
        if not post or not body or not _is_wotb_community_text(body):
            continue
        links: list[str] = []
        for href in re.findall(r'<a\b[^>]*\bhref="([^"]+)"', text_match.group(1)):
            value = html.unescape(href).strip()
            if value and value not in links:
                links.append(value)
        message_id = post.rsplit('/', 1)[-1].strip()
        url = f'https://t.me/{post}'
        out.append({
            'id': f'community:{source_id}:{message_id}',
            'source': 'community_bulletin',
            'source_label': source_label,
            'url': url,
            'title': _community_message_title(body),
            'description': body[:500],
            'category': 'Community Bulletin',
            'category_slug': source_id,
            'published_at': html.unescape(date_match.group(1)).strip(),
            'image': '',
            'body': body,
            'links': links[:12],
            'community_source_id': source_id,
            'community_post': post,
        })
    return out


def _decode_json_string(raw: str) -> str:
    try:
        value = json.loads(f'"{raw}"')
    except Exception:
        return html.unescape(str(raw or ''))
    return str(value)


def _extract_yt_initial_data(page_html: str) -> dict[str, Any]:
    text = str(page_html or '')
    marker = 'ytInitialData'
    start = text.find(marker)
    if start < 0:
        return {}
    idx = text.find('{', start + len(marker))
    if idx < 0:
        return {}
    depth = 0
    in_string = False
    escape = False
    for pos in range(idx, len(text)):
        ch = text[pos]
        if in_string:
            if escape:
                escape = False
            elif ch == '\\':
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    data = json.loads(text[idx:pos + 1])
                    return data if isinstance(data, dict) else {}
                except Exception:
                    return {}
    return {}


def _runs_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return ''
    if isinstance(value.get('simpleText'), str):
        return str(value.get('simpleText') or '')
    runs = value.get('runs') if isinstance(value.get('runs'), list) else []
    return ''.join(str(run.get('text') or '') for run in runs if isinstance(run, dict)).strip()


def _walk_dicts(value: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    stack = [value]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            out.append(cur)
            stack.extend(reversed(list(cur.values())))
        elif isinstance(cur, list):
            stack.extend(reversed(cur))
    return out


def _youtube_relative_published_at(raw: str) -> str:
    text = str(raw or '').strip().casefold()
    now = _now_dt()
    match = re.search(r'(\d+)\s+(second|minute|hour|day|week)s?\s+ago', text)
    if not match:
        match = re.search(r'vor\s+(\d+)\s+(sekunde|minute|stunde|tag|woche)n?', text)
    if match:
        amount = int(match.group(1))
        unit = match.group(2)
        if unit in {'second', 'sekunde'}:
            dt = now - timedelta(seconds=amount)
        elif unit == 'minute':
            dt = now - timedelta(minutes=amount)
        elif unit in {'hour', 'stunde'}:
            dt = now - timedelta(hours=amount)
        elif unit in {'day', 'tag'}:
            dt = now - timedelta(days=amount)
        else:
            dt = now - timedelta(weeks=amount)
        return dt.isoformat()
    if 'yesterday' in text or 'gestern' in text:
        return (now - timedelta(days=1)).isoformat()
    return str(raw or '').strip()


def _youtube_post_item_from_renderer(renderer: dict[str, Any], source: dict[str, str]) -> dict[str, Any]:
    post_id = str(renderer.get('postId') or '').strip()
    body = _runs_text(renderer.get('contentText')).strip()
    if not post_id or not body or not _is_wotb_community_text(body):
        return {}
    source_id = str(source.get('id') or 'youtube').strip()
    source_label = str(source.get('label') or source.get('url') or 'YouTube 社区动态').strip()
    author = _runs_text(renderer.get('authorText'))
    published_text = _runs_text(renderer.get('publishedTimeText'))
    endpoint = renderer.get('publishedTimeText') if isinstance(renderer.get('publishedTimeText'), dict) else {}
    url = ''
    runs = endpoint.get('runs') if isinstance(endpoint.get('runs'), list) else []
    for run in runs:
        if not isinstance(run, dict):
            continue
        nav = run.get('navigationEndpoint') if isinstance(run.get('navigationEndpoint'), dict) else {}
        meta = nav.get('commandMetadata') if isinstance(nav.get('commandMetadata'), dict) else {}
        web = meta.get('webCommandMetadata') if isinstance(meta.get('webCommandMetadata'), dict) else {}
        path = str(web.get('url') or '').strip()
        if path.startswith('/post/'):
            url = f'https://www.youtube.com{path}'
            break
    if not url:
        url = f'https://www.youtube.com/post/{post_id}'
    title = _community_message_title(body)
    return {
        'id': f'community:{source_id}:{post_id}',
        'source': 'community_bulletin',
        'source_label': source_label,
        'url': url,
        'title': title,
        'description': body[:500],
        'category': 'Community Bulletin',
        'category_slug': source_id,
        'published_at': _youtube_relative_published_at(published_text),
        'image': '',
        'body': body[:6000],
        'links': [url],
        'community_source_id': source_id,
        'community_post': post_id,
        'community_author': author,
        'dedupe_key': f'url:{url.rstrip("/").lower()}',
    }


def _extract_youtube_posts_items(page_html: str, source: dict[str, str]) -> list[dict[str, Any]]:
    data = _extract_yt_initial_data(page_html)
    out: list[dict[str, Any]] = []
    for node in _walk_dicts(data):
        renderer = node.get('backstagePostRenderer')
        if not isinstance(renderer, dict):
            continue
        item = _youtube_post_item_from_renderer(renderer, source)
        if item:
            out.append(item)
    return out


def _extract_youtube_post_microformat_item(page_html: str, source: dict[str, str]) -> dict[str, Any]:
    text = str(page_html or '')
    post_id_match = re.search(r'"externalPostId":"([^"]+)"', text)
    post_id = html.unescape(post_id_match.group(1)).strip() if post_id_match else ''
    if not post_id:
        url_match = re.search(r'https://www\.youtube\.com/post/([0-9A-Za-z_-]+)', text)
        post_id = html.unescape(url_match.group(1)).strip() if url_match else ''
    body_match = re.search(r'"discussionForumPosting"\s*:\s*\{.*?"text":"((?:\\.|[^"\\])*)"', text, flags=re.S)
    body = _decode_json_string(body_match.group(1)).strip() if body_match else ''
    if not post_id or not body or not _is_wotb_community_text(body):
        return {}
    source_id = str(source.get('id') or 'youtube').strip()
    source_label = str(source.get('label') or source.get('url') or 'YouTube 社区动态').strip()
    date_match = re.search(r'"datePublished":"([^"]+)"', text)
    url_match = re.search(r'"urlCanonical":"([^"]+)"', text)
    author_match = re.search(r'"pageOwnerDetails"\s*:\s*\{\s*"name":"((?:\\.|[^"\\])*)"', text)
    url = html.unescape(url_match.group(1)).strip() if url_match else f'https://www.youtube.com/post/{post_id}'
    author = _decode_json_string(author_match.group(1)).strip() if author_match else ''
    title = _community_message_title(body)
    return {
        'id': f'community:{source_id}:{post_id}',
        'source': 'community_bulletin',
        'source_label': source_label,
        'url': url,
        'title': title,
        'description': body[:500],
        'category': 'Community Bulletin',
        'category_slug': source_id,
        'published_at': html.unescape(date_match.group(1)).strip() if date_match else '',
        'image': '',
        'body': body[:6000],
        'links': [url],
        'community_source_id': source_id,
        'community_post': post_id,
        'community_author': author,
        'dedupe_key': f'url:{url.rstrip("/").lower()}',
    }


def _extract_youtube_community_items(page_html: str, source: dict[str, str]) -> list[dict[str, Any]]:
    items = _extract_youtube_posts_items(page_html, source)
    if items:
        return items
    item = _extract_youtube_post_microformat_item(page_html, source)
    if not item:
        return []
    return [item]


def _extract_source_community_items(page_html: str, source: dict[str, str]) -> list[dict[str, Any]]:
    url = str(source.get('url') or '').casefold()
    if 'youtube.com/' in url or 'youtu.be/' in url:
        return _extract_youtube_community_items(page_html, source)
    return _extract_community_items(page_html, source)


def _collect_items(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    feed_html = _fetch_url(str(cfg.get('feed_url') or DEFAULT_FEED_URL))
    items.extend(_extract_feed_items(feed_html, base_url=str(cfg.get('base_url') or DEFAULT_BASE_URL)))
    for url in list(cfg.get('official_article_urls') or []):
        if not str(url or '').strip():
            continue
        item = _configured_article_item(_fetch_url(str(url)), url=str(url))
        if item:
            items.append(item)
    if bool(cfg.get('community_enabled', True)):
        for source in list(cfg.get('community_sources') or []):
            if not isinstance(source, dict):
                continue
            page_html = _fetch_url(str(source.get('url') or ''))
            items.extend(_extract_source_community_items(page_html, {str(k): str(v) for k, v in source.items()}))
    return _dedupe_items(items)


def _normalize_key_text(raw: Any) -> str:
    text = html.unescape(str(raw or '')).casefold()
    text = re.sub(r'https?://\S+', ' ', text)
    text = re.sub(r'[^0-9a-z\u4e00-\u9fff]+', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def _event_dedupe_key(item: dict[str, Any]) -> str:
    haystack = ' '.join(
        str(item.get(field) or '')
        for field in ('id', 'title', 'description', 'category', 'category_slug', 'body')
    ).casefold()
    normalized = _normalize_key_text(haystack)
    if 'football festival' in normalized or ('футбольн' in haystack and 'фестивал' in haystack):
        return 'event:football-festival'
    return ''


def _item_dedupe_key(item: dict[str, Any]) -> str:
    event_key = _event_dedupe_key(item)
    if event_key:
        return event_key
    explicit = str(item.get('dedupe_key') or '').strip().lower()
    if explicit:
        return explicit
    title_key = _normalize_key_text(item.get('title'))
    if title_key:
        return f"title:{title_key}"
    url = str(item.get('url') or '').strip().lower()
    if url:
        return f"url:{url.rstrip('/')}"
    return f"id:{str(item.get('id') or '').strip()}"


def _dedupe_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        key = _item_dedupe_key(item)
        if not key or key in seen:
            continue
        copy = dict(item)
        copy['dedupe_key'] = key
        seen.add(key)
        out.append(copy)
    return out


def _item_publish_date(item: dict[str, Any]) -> str:
    raw = str(item.get('published_at') or '').strip()
    if not raw:
        return ''
    value = raw[:-1] + '+00:00' if raw.endswith('Z') else raw
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return raw[:10] if re.fullmatch(r'\d{4}-\d{2}-\d{2}.*', raw) else ''
    if dt.tzinfo is not None:
        dt = dt.astimezone()
    return dt.date().isoformat()


def _now_dt() -> datetime:
    return datetime.now().astimezone()


def _today_date_key() -> str:
    return _now_dt().date().isoformat()


def _is_today_item(item: dict[str, Any], *, today: str | None = None) -> bool:
    return _item_publish_date(item) == (today or _today_date_key())


def _mark_seen_item(state: dict[str, Any], seen: set[str], seen_keys: set[str], item: dict[str, Any], *, reason: str | None = None) -> None:
    iid = str(item.get('id') or '').strip()
    if not iid:
        return
    seen.add(iid)
    seen_keys.add(str(item.get('dedupe_key') or _item_dedupe_key(item)))
    if reason:
        state.setdefault('items', {})[iid] = {'item': item, 'skipped_reason': reason, 'ts': int(time.time())}


def _rebuild_seen_keys_from_state(state: dict[str, Any], seen_keys: set[str]) -> None:
    items = state.get('items') if isinstance(state.get('items'), dict) else {}
    for row in items.values():
        if not isinstance(row, dict):
            continue
        item = row.get('item') if isinstance(row.get('item'), dict) else row
        if isinstance(item, dict):
            key = _item_dedupe_key(item)
            if key:
                seen_keys.add(key)


def _extract_article(item: dict[str, Any]) -> dict[str, Any]:
    if str(item.get('source') or '') == 'community_bulletin':
        return dict(item)
    if str(item.get('body') or '').strip():
        return dict(item)
    url = str(item.get('url') or '').strip()
    if not url:
        return dict(item)
    page_html = _fetch_url(url)
    ctx = _extract_js_object(page_html)
    news_page = ctx.get('news_page') if isinstance(ctx.get('news_page'), dict) else {}
    content_html = str(news_page.get('content') or '')
    parser = _TextExtractor()
    parser.feed(content_html)
    body = parser.text()
    links = []
    for href in parser.hrefs:
        value = href.strip()
        if value.startswith('/'):
            value = DEFAULT_BASE_URL + value
        if value and value not in links:
            links.append(value)
    merged = dict(item)
    translation = news_page.get('translation') if isinstance(news_page.get('translation'), dict) else {}
    if translation:
        merged['title'] = str(translation.get('title') or merged.get('title') or '').strip()
        merged['description'] = str(translation.get('description') or merged.get('description') or '').strip()
    merged['body'] = body[:6000]
    merged['links'] = links[:12]
    return merged


def _qqma_prompt(article: dict[str, Any], *, min_confidence: float) -> str:
    source = str(article.get('source') or '').strip()
    source_label = str(article.get('source_label') or source or 'WoT Blitz 新闻来源').strip()
    if source == 'community_bulletin':
        source_rule = '来源为社区爆料时，只能按“社区爆料/未确认官方公告”口径转发；不要写成官方公告。'
    else:
        source_rule = '来源为 WoT Blitz 官网时，可按官方公告口径转发。'
    return (
        '你是 QQMA，负责评估 WoT Blitz 新闻/社区爆料并生成可转发中文公告。\n'
        '请只依据给定来源内容判断，不要编造。\n'
        '输出必须是严格 JSON，不要 Markdown，不要代码块。字段：\n'
        '{"should_forward": true/false, "confidence": 0-1, "reason": "中文理由", "message_zh": "可直接转发到QQ群的中文公告"}\n'
        f'转发门槛：confidence >= {min_confidence:.2f}，且内容与 WoT Blitz 新闻、更新、活动、爆料直接相关。\n'
        f'{source_rule}\n'
        'message_zh 只写要点摘要和原文链接，不要自行添加【WoT Blitz ...】标题前缀；来源标题由 watcher 统一添加。\n\n'
        f'【新闻来源】{source_label}\n'
        f"【标题】{article.get('title','')}\n"
        f"【分类】{article.get('category','')}\n"
        f"【发布时间】{article.get('published_at','')}\n"
        f"【摘要】{article.get('description','')}\n"
        f"【链接】{article.get('url','')}\n"
        f"【正文】\n{article.get('body','')}\n"
    )


def _parse_qqma_json_reply(reply: str) -> dict[str, Any]:
    text = str(reply or '').strip()
    if text.startswith('```'):
        text = re.sub(r'^```(?:json)?\s*', '', text, flags=re.I).strip()
        text = re.sub(r'\s*```$', '', text).strip()
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except Exception:
        m = re.search(r'\{.*\}', text, re.S)
        if not m:
            return {}
        try:
            data = json.loads(m.group(0))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}


def _queue_news_review(article: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    article_id = str(article.get('id') or '').strip()
    target_groups = [str(value).strip() for value in cfg.get('target_group_ids', []) if str(value).strip()]
    if not article_id:
        raise ValueError('wotb_news_article_id_missing')
    if not target_groups:
        raise ValueError('wotb_news_target_group_missing')
    prompt = _qqma_prompt(article, min_confidence=float(cfg.get('min_confidence') or 0.75))
    payload = {
        'content': prompt,
        'current_user_message': prompt,
        'message': prompt,
        'task_type': 'wotb_news_review',
        'conversation_context': {'recent': []},
        'current_speaker': {
            'user_id': 'system:wotb_news_watcher',
            'display_name': 'WoT Blitz News Watcher',
            'roles': ['system'],
        },
        'plugin_completion': {
            'plugin': 'wotb',
            'operation': NEWS_REVIEW_COMPLETION_OPERATION,
            'article_id': article_id,
        },
        '_ingress_started_at': time.time(),
    }
    return _bridge().submit_air_model_task(
        payload,
        scene='group',
        user_id='system:wotb_news_watcher',
        group_id=target_groups[0],
        message_id=article_id,
        session_id='business:wotb_news_review',
    )


def _should_deliver(review: dict[str, Any], min_confidence: float) -> bool:
    try:
        conf = float(review.get('confidence') or 0)
    except Exception:
        conf = 0.0
    return bool(review.get('should_forward')) and conf >= float(min_confidence or 0.75) and bool(str(review.get('message_zh') or '').strip())


def _source_title_prefix(article: dict[str, Any]) -> str:
    source = str(article.get('source') or '').strip()
    if source == 'community_bulletin':
        return 'WoT Blitz 社区爆料'
    return 'WoT Blitz 官网公告'


def _strip_model_title_prefix(message: str) -> str:
    lines = str(message or '').strip().splitlines()
    if not lines:
        return ''
    first = lines[0].strip()
    if re.fullmatch(r'【WoT Blitz[^】]{0,24}(?:公告|爆料|新闻)】.*', first):
        return '\n'.join(lines[1:]).strip()
    return '\n'.join(lines).strip()


def _build_forward_message(article: dict[str, Any], review: dict[str, Any]) -> str:
    title = str(article.get('title') or '').strip()
    header = f'【{_source_title_prefix(article)}】{title}'.strip()
    body = _strip_model_title_prefix(str(review.get('message_zh') or ''))
    return f'{header}\n\n{body}'.strip()


def _mark_essence_if_sent(group_id: str, send_result: dict[str, Any], *, article_id: str) -> dict[str, Any]:
    message_id = str(send_result.get('message_id') or '').strip()
    if not bool(send_result.get('success')) or bool(send_result.get('skipped')) or not message_id:
        return {'success': False, 'skipped': True, 'reason': 'missing_sent_message_id'}
    res = get_snowluma_client().set_essence_msg(message_id)
    _bridge().audit('wotb_news_essence_mark_result', group_id=_bridge().safe_group_id(group_id), article_id=article_id, message_id=message_id, success=bool(res.get('ok')), status_code=int(res.get('status_code') or 0))
    return {'success': bool(res.get('ok')), 'message_id': message_id, 'result': res}


def _is_official_news_source(article: dict[str, Any]) -> bool:
    return str(article.get('source') or '').strip() == 'wotblitz_news'


def _deliver_to_groups(message: str, group_ids: list[str], *, article: dict[str, Any]) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    article_id = str(article.get('id') or '').strip()
    url = str(article.get('url') or '').strip()
    mark_essence = _is_official_news_source(article)
    for gid in group_ids:
        res = send_group_text(gid, message, source='wotb_news_watch', context={'article_id': article_id, 'url': url}, dedupe_ttl_seconds=86400)
        if mark_essence:
            essence = _mark_essence_if_sent(gid, res, article_id=article_id)
        else:
            essence = {'success': False, 'skipped': True, 'reason': 'non_official_source'}
        results.append({'group_id': gid, 'success': bool(res.get('success')), 'essence_success': bool(essence.get('success')), 'result': res, 'essence': essence})
    return results


def complete_news_review(completion: dict[str, Any], raw_output: str) -> dict[str, Any]:
    """Finalize one durable AIR MCP review through the watcher-owned state and output path."""
    article_id = str(completion.get('article_id') or '').strip()
    if completion.get('operation') != NEWS_REVIEW_COMPLETION_OPERATION or not article_id:
        return {'status': 'invalid_completion', 'sent': 0}
    cfg = _cfg()
    state_path = cfg['state_path'] if isinstance(cfg.get('state_path'), Path) else STATE_PATH
    with _LOCK:
        state = _read_json(state_path, {'seen_ids': [], 'sent_ids': [], 'items': {}})
        items = state.get('items') if isinstance(state.get('items'), dict) else {}
        row = items.get(article_id) if isinstance(items.get(article_id), dict) else None
        if row is None:
            _bridge().audit('wotb_news_review_completion_missing', article_id=article_id)
            return {'status': 'missing_pending_review', 'sent': 0}
        if str(row.get('status') or '') != 'review_pending':
            return {'status': 'already_completed', 'sent': 0}
        article = row.get('article') if isinstance(row.get('article'), dict) else {}
        item = row.get('item') if isinstance(row.get('item'), dict) else article
        review = _parse_qqma_json_reply(raw_output)
        delivered: list[dict[str, Any]] = []
        status = 'review_rejected'
        if not review:
            status = 'review_invalid'
        elif _should_deliver(review, float(cfg.get('min_confidence') or 0.75)):
            message = _build_forward_message(article, review)
            delivered = _deliver_to_groups(message, list(cfg.get('target_group_ids') or []), article=article)
            status = 'delivered' if any(result.get('success') for result in delivered) else 'delivery_failed'
            if any(result.get('success') for result in delivered):
                sent_ids = state.setdefault('sent_ids', [])
                if article_id not in sent_ids:
                    sent_ids.append(article_id)
        row.update({
            'item': item,
            'article': article,
            'review': review,
            'delivered': delivered,
            'status': status,
            'completed_at': int(time.time()),
        })
        state['last_review_completed_at'] = int(time.time())
        _write_json(state_path, state)
        sent = sum(1 for result in delivered if result.get('success'))
        _bridge().audit(
            'wotb_news_review_completed',
            article_id=article_id,
            source=str(item.get('source') or ''),
            confidence=str(review.get('confidence') or ''),
            status=status,
            sent=sent,
            target_groups=[_bridge().safe_group_id(value) for value in list(cfg.get('target_group_ids') or [])],
        )
        return {'status': status, 'sent': sent, 'delivered': delivered}


def check_once(*, bootstrap: bool = False) -> dict[str, Any]:
    cfg = _cfg()
    if not cfg.get('enabled'):
        return {'ok': True, 'enabled': False, 'new_items': 0, 'sent': 0}
    state_path = cfg['state_path'] if isinstance(cfg.get('state_path'), Path) else STATE_PATH
    with _LOCK:
        state = _read_json(state_path, {'seen_ids': [], 'sent_ids': [], 'items': {}})
        seen = set(str(x) for x in (state.get('seen_ids') if isinstance(state.get('seen_ids'), list) else []))
        seen_keys = set(str(x) for x in (state.get('seen_keys') if isinstance(state.get('seen_keys'), list) else []))
        state.pop('review_retry_counts', None)
        _rebuild_seen_keys_from_state(state, seen_keys)
        items = _collect_items(cfg)
        new_items = [item for item in items if str(item.get('id') or '') not in seen and str(item.get('dedupe_key') or _item_dedupe_key(item)) not in seen_keys]
        if bootstrap:
            for item in items:
                _mark_seen_item(state, seen, seen_keys, item)
            state['seen_ids'] = sorted(seen)
            state['seen_keys'] = sorted(seen_keys)
            state['last_checked_at'] = int(time.time())
            _write_json(state_path, state)
            return {'ok': True, 'bootstrapped': True, 'seen_count': len(seen), 'seen_key_count': len(seen_keys), 'new_items': len(new_items), 'sent': 0}
        skipped_by_date: list[dict[str, Any]] = []
        if bool(cfg.get('only_publish_date_today', True)):
            today = _today_date_key()
            to_process_candidates: list[dict[str, Any]] = []
            for item in new_items:
                if _is_today_item(item, today=today):
                    to_process_candidates.append(item)
                else:
                    skipped_by_date.append(item)
                    _mark_seen_item(state, seen, seen_keys, item, reason=f'publish_date_not_today:{_item_publish_date(item) or "missing"}')
                    _bridge().audit('wotb_news_item_skipped_by_publish_date', article_id=str(item.get('id') or ''), source=str(item.get('source') or ''), published_at=str(item.get('published_at') or ''), today=today, title=_bridge().preview_text(str(item.get('title') or ''), 120))
        else:
            to_process_candidates = new_items
        to_process = to_process_candidates[: int(cfg.get('max_new_items_per_run') or 1)]
        sent = 0
        processed: list[dict[str, Any]] = []
        for item in to_process:
            iid = str(item.get('id') or '')
            if not iid:
                continue
            try:
                article = _extract_article(item)
                queued = _queue_news_review(article, cfg)
                queue_failures = state.get('queue_failures') if isinstance(state.get('queue_failures'), dict) else {}
                queue_failures.pop(iid, None)
                if queue_failures:
                    state['queue_failures'] = queue_failures
                else:
                    state.pop('queue_failures', None)
                state.setdefault('items', {})[iid] = {
                    'item': item,
                    'article': article,
                    'review': {},
                    'delivered': [],
                    'status': 'review_pending',
                    'task_id': str(queued.get('task_id') or ''),
                    'session_id': str(queued.get('session_id') or ''),
                    'ts': int(time.time()),
                }
                _mark_seen_item(state, seen, seen_keys, item)
                processed.append({'id': iid, 'queued': True, 'task_id': str(queued.get('task_id') or ''), 'title': item.get('title')})
                _bridge().audit('wotb_news_review_queued', article_id=iid, source=str(item.get('source') or ''), dedupe_key=str(item.get('dedupe_key') or ''), title=_bridge().preview_text(str(item.get('title') or ''), 120), task_id=str(queued.get('task_id') or ''), session_id=str(queued.get('session_id') or ''))
            except Exception as exc:
                state.setdefault('queue_failures', {})[iid] = {
                    'error_type': exc.__class__.__name__,
                    'error': _bridge().preview_text(str(exc), 200),
                    'ts': int(time.time()),
                }
                processed.append({'id': iid, 'queued': False, 'retry_pending': True, 'title': item.get('title')})
                _bridge().audit('wotb_news_item_failed', article_id=iid, title=_bridge().preview_text(str(item.get('title') or ''), 120), error_type=exc.__class__.__name__, error=_bridge().preview_text(str(exc), 200))
        state['seen_ids'] = sorted(seen)
        state['seen_keys'] = sorted(seen_keys)
        state['last_checked_at'] = int(time.time())
        _write_json(state_path, state)
        return {'ok': True, 'enabled': True, 'new_items': len(new_items), 'date_eligible_items': len(to_process_candidates), 'date_skipped_items': len(skipped_by_date), 'processed': processed, 'sent': sent, 'target_group_ids': list(cfg.get('target_group_ids') or [])}
