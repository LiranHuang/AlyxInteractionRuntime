#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import wotb_news_watcher as watcher


FEED_HTML = '''<script>
var context = {"grid":{"widgets":[{"widget_type":"news","page":{"category":{"slug":"common","title":"General"},"slug":"preview-weekend-guide","publication_start_at":"2026-05-29T13:00:00","translation":{"title":"Preview Weekend: Links, Instructions, and Rewards!","description":"Play and receive rewards."},"images":{"big":"https://example/img.jpg"}}},{"widget_type":"news","page":{"category":{"slug":"updates","title":"Updates"},"slug":"older-update","publication_start_at":"2026-05-20T13:00:00","translation":{"title":"Older Update","description":"Older item."},"images":{"big":"https://example/older.jpg"}}}]}};
</script>'''

ARTICLE_HTML = '''<script>
var context = {"news_page":{"translation":{"title":"Preview Weekend: Links, Instructions, and Rewards!","description":"Play and receive rewards."},"content":"<div><p>Join the Preview Weekend on May 29–31.</p><ul><li>3 battles: Premium Account</li><li>10 battles: 1,000 Gold</li></ul></div>"}};
</script>'''

CONFIGURED_ARTICLE_HTML = '''<script>
var context = {"news_page":{"category":{"slug":"updates","title":"Updates"},"slug":"world-of-tanks-blitz-reforged-update-postponed","publication_start_at":"2026-06-08T09:00:00","translation":{"title":"World of Tanks Blitz Reforged Update Release Is Postponed","description":"Important news about the results of the Preview Weekend"},"images":{"big":"https://example/postponed.jpg"},"content":"<div><p>Dear players,</p><blockquote>The update will not be released on June 17, as previously planned.</blockquote><p>Performance and technical stability concerns appeared in your feedback.</p></div>"}};
</script>'''

COMMUNITY_HTML = '''<main>
<div class="tgme_widget_message_wrap js-widget_message_wrap">
  <div class="tgme_widget_message" data-post="Channel_GSN/1084">
    <div class="tgme_widget_message_text js-message_text">
      ❗ WG has not published the full Type 5 Heavy series.<br>
      Level 8: O-Ho. Level 9: Type 4 Heavy. Level 10: Type 5 Heavy Zetsu.<br>
      #news #wot_blitz
    </div>
    <a class="tgme_widget_message_date" href="/Channel_GSN/1084"><time datetime="2026-06-02T13:35:02+00:00"></time></a>
  </div>
</div>
<div class="tgme_widget_message_wrap js-widget_message_wrap">
  <div class="tgme_widget_message" data-post="Channel_GSN/1083">
    <div class="tgme_widget_message_text js-message_text">Unrelated World of Tanks PC note #wot</div>
    <a class="tgme_widget_message_date" href="/Channel_GSN/1083"><time datetime="2026-06-02T12:35:02+00:00"></time></a>
  </div>
</div>
</main>'''


def test_extract_feed_items_from_official_context() -> None:
    items = watcher._extract_feed_items(FEED_HTML, base_url='https://wotblitz.com')
    assert len(items) == 2
    item = items[0]
    assert item['id'] == 'common:preview-weekend-guide'
    assert item['url'] == 'https://wotblitz.com/en/news/common/preview-weekend-guide/'
    assert item['title'] == 'Preview Weekend: Links, Instructions, and Rewards!'


def test_configured_official_article_url_extracts_news_page_context() -> None:
    item = watcher._configured_article_item(
        CONFIGURED_ARTICLE_HTML,
        url='https://eu.wotblitz.com/en/news/preview/2730/?access_code=token',
    )
    assert item['id'] == 'configured:updates:world-of-tanks-blitz-reforged-update-postponed'
    assert item['source'] == 'wotblitz_news'
    assert item['source_label'] == 'WoT Blitz 官网配置公告'
    assert item['published_at'] == '2026-06-08T09:00:00'
    assert item['title'] == 'World of Tanks Blitz Reforged Update Release Is Postponed'
    assert 'will not be released on June 17' in item['body']


def test_extract_community_items_from_telegram_public_page() -> None:
    items = watcher._extract_community_items(COMMUNITY_HTML, {'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'})
    assert len(items) == 1
    item = items[0]
    assert item['id'] == 'community:gsn:1084'
    assert item['source'] == 'community_bulletin'
    assert item['source_label'] == 'GSN Telegram 社区爆料'
    assert item['url'] == 'https://t.me/Channel_GSN/1084'
    assert 'Type 5 Heavy Zetsu' in item['body']
    assert item['published_at'].startswith('2026-06-02T')


def test_dedupe_items_collapses_same_title_before_send_path() -> None:
    official = {
        'id': 'common:reforged-update',
        'source': 'wotblitz_news',
        'title': 'The Reforged Update Releases on June 17',
        'url': 'https://wotblitz.com/en/news/common/reforged-update/',
    }
    community = {
        'id': 'community:gsn:1084',
        'source': 'community_bulletin',
        'title': 'The Reforged Update Releases on June 17',
        'url': 'https://t.me/Channel_GSN/1084',
    }
    deduped = watcher._dedupe_items([official, community])
    assert len(deduped) == 1
    assert deduped[0]['id'] == 'common:reforged-update'


def test_qqma_prompt_has_single_source_semantic_owner() -> None:
    article = watcher._extract_community_items(COMMUNITY_HTML, {'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'})[0]
    prompt = watcher._qqma_prompt(article, min_confidence=0.75)
    assert '社区爆料/未确认官方公告' in prompt
    assert '来源标题由 watcher 统一添加' in prompt
    assert prompt.count('【新闻来源】') == 1
    assert 'Community Announcements 视为官方来源' not in prompt
    assert 'message_zh 要包含：标题' not in prompt


def test_build_forward_message_uses_watcher_owned_source_title() -> None:
    article = watcher._extract_community_items(COMMUNITY_HTML, {'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'})[0]
    review = {
        'message_zh': '【WoT Blitz 官方公告】Type 5 Heavy Zetsu\n\n要点：\n- 社区爆料称日重线包含 Type 5 Heavy Zetsu。\n\n原文链接：https://t.me/Channel_GSN/1084'
    }
    message = watcher._build_forward_message(article, review)
    assert message.startswith('【WoT Blitz 社区爆料】')
    assert message.count('【WoT Blitz 社区爆料】') == 1
    assert '【WoT Blitz 官方公告】' not in message
    assert 't.me/Channel_GSN/1084' in message


def test_check_once_routes_new_item_through_qqma_before_group_send() -> None:
    sent: list[tuple[str, str]] = []
    essences: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        original_cfg = watcher._cfg
        original_fetch = watcher._fetch_url
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        original_client = watcher.get_napcat_client
        original_today = watcher._today_date_key
        try:
            watcher._today_date_key = lambda: '2026-05-29'
            watcher._cfg = lambda: {
                'enabled': True,
                'feed_url': 'https://wotblitz.com/en/news/',
                'base_url': 'https://wotblitz.com',
                'community_enabled': False,
                'community_sources': [],
                'target_group_ids': ['111840729', '894271601'],
                'worker_endpoint': 'http://127.0.0.1:18916/generate',
                'min_confidence': 0.75,
                'max_new_items_per_run': 1,
                'only_publish_date_today': True,
                'state_path': state_path,
            }
            watcher._fetch_url = lambda url, timeout=20: ARTICLE_HTML if 'preview-weekend-guide' in url else FEED_HTML
            watcher._evaluate_with_qqma = lambda article, cfg: {
                'should_forward': True,
                'confidence': 0.93,
                'reason': '官网新闻',
                'message_zh': f"【WoT Blitz 新闻】{article['title']}\n来源：{article['url']}",
            }
            watcher.send_group_text = lambda gid, text, **kwargs: sent.append((gid, text)) or {'success': True, 'message_id': str(9000 + len(sent))}
            watcher.get_napcat_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: essences.append(str(mid)) or {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}})()
            result = watcher.check_once()
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_napcat_client = original_client
            watcher._today_date_key = original_today
    assert result['sent'] == 2
    assert [gid for gid, _text in sent] == ['111840729', '894271601']
    assert essences == ['9001', '9002']
    assert 'Preview Weekend' in sent[0][1]


def test_check_once_routes_configured_official_article_url_through_same_path() -> None:
    sent: list[tuple[str, str, dict]] = []
    essences: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        original_cfg = watcher._cfg
        original_fetch = watcher._fetch_url
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        original_client = watcher.get_napcat_client
        original_today = watcher._today_date_key
        try:
            watcher._today_date_key = lambda: '2026-06-08'
            watcher._cfg = lambda: {
                'enabled': True,
                'feed_url': 'https://wotblitz.com/en/news/',
                'base_url': 'https://wotblitz.com',
                'official_article_urls': ['https://eu.wotblitz.com/en/news/preview/2730/?access_code=token'],
                'community_enabled': False,
                'community_sources': [],
                'target_group_ids': ['1072756612'],
                'worker_endpoint': 'http://127.0.0.1:18916/generate',
                'min_confidence': 0.75,
                'max_new_items_per_run': 1,
                'only_publish_date_today': True,
                'state_path': state_path,
            }
            watcher._fetch_url = lambda url, timeout=20: CONFIGURED_ARTICLE_HTML if 'preview/2730' in url else FEED_HTML.replace('widgets', 'widgets_empty').replace('"widgets_empty":[', '"widgets":[],"unused":[')
            watcher._evaluate_with_qqma = lambda article, cfg: {
                'should_forward': True,
                'confidence': 0.96,
                'reason': '官网配置公告',
                'message_zh': f"要点：重铸版不再于 6 月 17 日发布。\n原文链接：{article['url']}",
            }
            watcher.send_group_text = lambda gid, text, **kwargs: sent.append((gid, text, kwargs)) or {'success': True, 'message_id': '9201'}
            watcher.get_napcat_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: essences.append(str(mid)) or {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            state_after = watcher._read_json(state_path, {})
            second = watcher.check_once()
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_napcat_client = original_client
            watcher._today_date_key = original_today
    assert result['sent'] == 1
    assert second['sent'] == 0
    assert sent[0][0] == '1072756612'
    assert sent[0][1].startswith('【WoT Blitz 官网公告】World of Tanks Blitz Reforged Update Release Is Postponed')
    assert sent[0][2]['source'] == 'wotb_news_watch'
    assert essences == ['9201']
    assert 'configured:updates:world-of-tanks-blitz-reforged-update-postponed' in state_after['seen_ids']


def test_check_once_routes_community_item_through_same_qqma_and_send_path() -> None:
    sent: list[tuple[str, str, dict]] = []
    essence_calls: list[str] = []
    state_after: dict = {}
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        original_cfg = watcher._cfg
        original_fetch = watcher._fetch_url
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        original_client = watcher.get_napcat_client
        original_today = watcher._today_date_key
        try:
            watcher._today_date_key = lambda: '2026-06-02'
            watcher._cfg = lambda: {
                'enabled': True,
                'feed_url': 'https://wotblitz.com/en/news/',
                'base_url': 'https://wotblitz.com',
                'community_enabled': True,
                'community_sources': [{'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'}],
                'target_group_ids': ['111840729'],
                'worker_endpoint': 'http://127.0.0.1:18916/generate',
                'min_confidence': 0.75,
                'max_new_items_per_run': 1,
                'only_publish_date_today': True,
                'state_path': state_path,
            }
            watcher._fetch_url = lambda url, timeout=20: COMMUNITY_HTML if 't.me' in url else FEED_HTML.replace('widgets', 'widgets_empty').replace('"widgets_empty":[', '"widgets":[],"unused":[')
            watcher._evaluate_with_qqma = lambda article, cfg: {
                'should_forward': True,
                'confidence': 0.95,
                'reason': '社区爆料',
                'message_zh': f"【WoT Blitz 新闻】{article['title']}\n要点：Type 5 Heavy Zetsu / O-Ho / Type 4 Heavy\n来源：{article['url']}",
            }
            watcher.send_group_text = lambda gid, text, **kwargs: sent.append((gid, text, kwargs)) or {'success': True, 'message_id': '9101'}
            watcher.get_napcat_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: essence_calls.append(str(mid)) or {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            state_after = watcher._read_json(state_path, {})
            second = watcher.check_once()
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_napcat_client = original_client
            watcher._today_date_key = original_today
    assert result['sent'] == 1
    assert second['sent'] == 0
    assert len(sent) == 1
    assert sent[0][0] == '111840729'
    assert sent[0][2]['source'] == 'wotb_news_watch'
    assert 'Type 5 Heavy Zetsu' in sent[0][1]
    assert sent[0][1].startswith('【WoT Blitz 社区爆料】')
    assert '【WoT Blitz 官方公告】' not in sent[0][1]
    assert essence_calls == []
    delivered = state_after['items']['community:gsn:1084']['delivered']
    assert delivered[0]['essence']['reason'] == 'non_official_source'


def test_check_once_skips_non_today_items_before_qqma_and_send() -> None:
    sent: list[tuple[str, str, dict]] = []
    evaluated: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        original_cfg = watcher._cfg
        original_fetch = watcher._fetch_url
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        original_client = watcher.get_napcat_client
        original_today = watcher._today_date_key
        try:
            watcher._today_date_key = lambda: '2026-06-02'
            watcher._cfg = lambda: {
                'enabled': True,
                'feed_url': 'https://wotblitz.com/en/news/',
                'base_url': 'https://wotblitz.com',
                'community_enabled': True,
                'community_sources': [{'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'}],
                'target_group_ids': ['1072756612'],
                'worker_endpoint': 'http://127.0.0.1:18916/generate',
                'min_confidence': 0.75,
                'max_new_items_per_run': 1,
                'only_publish_date_today': True,
                'state_path': state_path,
            }
            old_community_html = COMMUNITY_HTML.replace('2026-06-02T13:35:02+00:00', '2026-05-22T13:35:02+00:00')
            watcher._fetch_url = lambda url, timeout=20: old_community_html if 't.me' in url else FEED_HTML
            watcher._evaluate_with_qqma = lambda article, cfg: evaluated.append(str(article.get('id'))) or {
                'should_forward': True,
                'confidence': 0.95,
                'reason': 'would forward',
                'message_zh': 'would send',
            }
            watcher.send_group_text = lambda gid, text, **kwargs: sent.append((gid, text, kwargs)) or {'success': True, 'message_id': '9101'}
            watcher.get_napcat_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            state = watcher._read_json(state_path, {})
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_napcat_client = original_client
            watcher._today_date_key = original_today
    assert result['sent'] == 0
    assert result['date_eligible_items'] == 0
    assert result['date_skipped_items'] == 3
    assert sent == []
    assert evaluated == []
    skipped = state.get('items', {})
    assert skipped['community:gsn:1084']['skipped_reason'] == 'publish_date_not_today:2026-05-22'


def run() -> dict:
    test_extract_feed_items_from_official_context()
    test_extract_community_items_from_telegram_public_page()
    test_dedupe_items_collapses_same_title_before_send_path()
    test_qqma_prompt_has_single_source_semantic_owner()
    test_build_forward_message_uses_watcher_owned_source_title()
    test_check_once_routes_new_item_through_qqma_before_group_send()
    test_check_once_routes_community_item_through_same_qqma_and_send_path()
    test_check_once_skips_non_today_items_before_qqma_and_send()
    return {'passed': True}


if __name__ == '__main__':
    print(run())
