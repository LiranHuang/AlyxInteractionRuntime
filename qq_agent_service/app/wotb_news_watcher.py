from __future__ import annotations

import html
import json
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id
from qq_agent_service.app.config_service import PROJECT_ROOT, SERVICE_ROOT, get_feature_config
from qq_agent_service.app.napcat_client import get_napcat_client
from qq_agent_service.app.outbound_service import send_group_text

STATE_PATH = SERVICE_ROOT / 'state' / 'wotb_news_watch.json'
STATE_LOCK_PATH = SERVICE_ROOT / 'state' / 'wotb_news_watch.lock'
DEFAULT_FEED_URL = 'https://wotblitz.com/en/news/'
DEFAULT_BASE_URL = 'https://wotblitz.com'
DEFAULT_COMMUNITY_SOURCES = [
    {'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'},
]
DEFAULT_TARGET_GROUPS = ['111840729', '894271601']
DEFAULT_WORKER_ENDPOINT = 'http://127.0.0.1:18916/generate'
USER_AGENT = 'QQAgent-WoTBlitz-NewsWatcher/1.0 (+https://wotblitz.com/en/news/)'
_LOCK = threading.RLock()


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
    raw = get_feature_config('wotb_news')
    cfg = raw if isinstance(raw, dict) else {}
    return {
        'enabled': bool(cfg.get('enabled', True)),
        'feed_url': str(cfg.get('feed_url') or DEFAULT_FEED_URL).strip(),
        'base_url': str(cfg.get('base_url') or DEFAULT_BASE_URL).strip().rstrip('/'),
        'official_article_urls': _official_article_urls(cfg.get('official_article_urls')),
        'community_enabled': bool(cfg.get('community_enabled', True)),
        'community_sources': _community_sources(cfg.get('community_sources')),
        'target_group_ids': [str(x).strip() for x in (cfg.get('target_group_ids') if isinstance(cfg.get('target_group_ids'), list) else DEFAULT_TARGET_GROUPS) if str(x).strip()],
        'worker_endpoint': str(cfg.get('worker_endpoint') or DEFAULT_WORKER_ENDPOINT).strip(),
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
        path = PROJECT_ROOT / value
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
    req = urllib.request.Request(str(url), headers={'User-Agent': USER_AGENT})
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
            return preview_text(text, 120)
    return 'WoT Blitz 社区爆料'


def _is_wotb_community_text(text: str) -> bool:
    haystack = str(text or '').casefold()
    return any(token in haystack for token in ('wot_blitz', 'wot blitz', 'world of tanks blitz', 'tanks blitz', 'type 5 heavy', 'o-ho', 'reforged'))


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
            items.extend(_extract_community_items(page_html, {str(k): str(v) for k, v in source.items()}))
    return _dedupe_items(items)


def _normalize_key_text(raw: Any) -> str:
    text = html.unescape(str(raw or '')).casefold()
    text = re.sub(r'https?://\S+', ' ', text)
    text = re.sub(r'[^0-9a-z\u4e00-\u9fff]+', ' ', text)
    return re.sub(r'\s+', ' ', text).strip()


def _item_dedupe_key(item: dict[str, Any]) -> str:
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


def _today_date_key() -> str:
    return datetime.now().astimezone().date().isoformat()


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


def _post_json(url: str, payload: dict[str, Any], *, timeout: int = 90) -> dict[str, Any]:
    data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    req = urllib.request.Request(str(url), data=data, headers={'Content-Type': 'application/json; charset=utf-8', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode('utf-8', 'ignore')
        parsed = json.loads(raw) if raw else {}
        return parsed if isinstance(parsed, dict) else {}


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


def _evaluate_with_qqma(article: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    payload = {
        'current_user_message': _qqma_prompt(article, min_confidence=float(cfg.get('min_confidence') or 0.75)),
        'message': _qqma_prompt(article, min_confidence=float(cfg.get('min_confidence') or 0.75)),
        'task_type': 'wotb_news_review',
        'session_key': 'agent:qqmanageragent:main',
        'conversation_context': {'recent': []},
        'current_speaker': {'user_id': 'system:wotb_news_watcher', 'display_name': 'WoT Blitz News Watcher'},
        'submit_only': False,
    }
    response = _post_json(str(cfg.get('worker_endpoint') or DEFAULT_WORKER_ENDPOINT), payload)
    reply = str(response.get('reply') or '')
    data = _parse_qqma_json_reply(reply)
    data['_worker_ok'] = bool(response.get('ok'))
    return data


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
    res = get_napcat_client().set_essence_msg(message_id)
    audit('wotb_news_essence_mark_result', group_id=safe_group_id(group_id), article_id=article_id, message_id=message_id, success=bool(res.get('ok')), status_code=int(res.get('status_code') or 0))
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


def check_once(*, bootstrap: bool = False) -> dict[str, Any]:
    cfg = _cfg()
    if not cfg.get('enabled'):
        return {'ok': True, 'enabled': False, 'new_items': 0, 'sent': 0}
    state_path = cfg['state_path'] if isinstance(cfg.get('state_path'), Path) else STATE_PATH
    with _LOCK:
        state = _read_json(state_path, {'seen_ids': [], 'sent_ids': [], 'items': {}})
        seen = set(str(x) for x in (state.get('seen_ids') if isinstance(state.get('seen_ids'), list) else []))
        seen_keys = set(str(x) for x in (state.get('seen_keys') if isinstance(state.get('seen_keys'), list) else []))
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
                    audit('wotb_news_item_skipped_by_publish_date', article_id=str(item.get('id') or ''), source=str(item.get('source') or ''), published_at=str(item.get('published_at') or ''), today=today, title=preview_text(str(item.get('title') or ''), 120))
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
                review = _evaluate_with_qqma(article, cfg)
                delivered: list[dict[str, Any]] = []
                if _should_deliver(review, float(cfg.get('min_confidence') or 0.75)):
                    message = _build_forward_message(article, review)
                    delivered = _deliver_to_groups(message, list(cfg.get('target_group_ids') or []), article=article)
                    sent += sum(1 for x in delivered if x.get('success'))
                    state.setdefault('sent_ids', []).append(iid)
                state.setdefault('items', {})[iid] = {'item': item, 'review': review, 'delivered': delivered, 'ts': int(time.time())}
                _mark_seen_item(state, seen, seen_keys, item)
                processed.append({'id': iid, 'forwarded': bool(delivered), 'confidence': review.get('confidence'), 'title': item.get('title')})
                audit('wotb_news_item_processed', article_id=iid, source=str(item.get('source') or ''), dedupe_key=str(item.get('dedupe_key') or ''), title=preview_text(str(item.get('title') or ''), 120), confidence=str(review.get('confidence') or ''), forwarded=bool(delivered), target_groups=[safe_group_id(x) for x in list(cfg.get('target_group_ids') or [])])
            except Exception as exc:
                audit('wotb_news_item_failed', article_id=iid, title=preview_text(str(item.get('title') or ''), 120), error_type=exc.__class__.__name__, error=preview_text(str(exc), 200))
        state['seen_ids'] = sorted(seen)
        state['seen_keys'] = sorted(seen_keys)
        state['last_checked_at'] = int(time.time())
        _write_json(state_path, state)
        return {'ok': True, 'enabled': True, 'new_items': len(new_items), 'date_eligible_items': len(to_process_candidates), 'date_skipped_items': len(skipped_by_date), 'processed': processed, 'sent': sent, 'target_group_ids': list(cfg.get('target_group_ids') or [])}
