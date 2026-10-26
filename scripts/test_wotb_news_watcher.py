#!/usr/bin/env python3
from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.wotb import news_watcher as watcher
from qqa_plugin_sdk import FrameworkBridge


watcher.configure_framework_bridge(FrameworkBridge(
    feature_config=lambda _name: {},
    project_root=ROOT,
    service_root=ROOT / 'qq_agent_service',
    session_key=lambda _agent: 'test-session',
    audit_event=lambda _event, _payload: None,
    preview_text=lambda text, limit: str(text)[:limit],
    safe_group_id=lambda value: str(value),
    worker_post_json=lambda _url, _payload, _timeout, _agent: {},
    send_group_text=lambda *_args, **_kwargs: {'success': False},
    mark_group_essence=lambda _message_id: {'ok': False},
))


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

FOOTBALL_COMMUNITY_HTML = '''<main>
<div class="tgme_widget_message_wrap js-widget_message_wrap">
  <div class="tgme_widget_message" data-post="Channel_GSN/3576">
    <div class="tgme_widget_message_text js-message_text">
      ❗ С 4 по 20 июля участвуй в событии «Футбольный фестиваль» в WoT Blitz ⚽<br>
      Талисман твоей команды — медоед Рико — уже выше.<br>
      #wot_blitz
    </div>
    <a class="tgme_widget_message_date" href="/Channel_GSN/3576"><time datetime="2026-07-03T14:34:00+00:00"></time></a>
  </div>
</div>
</main>'''

YOUTUBE_POST_HTML = r'''<script>
var ytInitialData = {"microformat":{"microformatDataRenderer":{"urlCanonical":"https://www.youtube.com/post/Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq","pageOwnerDetails":{"name":"WoTBlitzGoose"},"publishDate":"2026-06-30T07:29:55.954009-07:00","postDetails":{"externalPostId":"Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq","discussionForumPosting":{"type":"https://schema.org/DiscussionForumPosting","url":"https://www.youtube.com/post/Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq","datePublished":"2026-06-30T07:29:55.954009-07:00","headline":"Post by WoTBlitzGoose","text":"12 Year Reward crate:\r\n30 Days of prem\r\n1,200 Gold\r\n120,000 Free XP\r\nAvatar \r\nProfile Background (Unreleased) \r\n\r\nA selection of rewards similar to 11 year rewards featuring a choice between:\r\nXM-66F\r\nObj 777 II\r\nAlpha Predator Certificate","author":{"type":"https://schema.org/Person","name":"WoTBlitzGoose","url":"https://www.youtube.com/@WotBlitzGoose"}}}}}};
</script>'''

YOUTUBE_POSTS_HTML = '''<script>
var ytInitialData = {"contents": {"twoColumnBrowseResultsRenderer": {"tabs": [{"tabRenderer": {"content": {"sectionListRenderer": {"contents": [{"itemSectionRenderer": {"contents": [{"backstagePostThreadRenderer": {"post": {"backstagePostRenderer": {"postId": "Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq", "authorText": {"runs": [{"text": "WoTBlitzGoose"}]}, "contentText": {"runs": [{"text": "12 Year Reward crate:\\r\\n30 Days of prem\\r\\n1,200 Gold\\r\\n120,000 Free XP\\r\\nAvatar \\r\\nProfile Background (Unreleased) \\r\\n\\r\\nA selection of rewards similar to 11 year rewards featuring a choice between:\\r\\nXM-66F\\r\\nObj 777 II\\r\\nAlpha Predator Certificate"}]}, "publishedTimeText": {"runs": [{"text": "5 hours ago", "navigationEndpoint": {"commandMetadata": {"webCommandMetadata": {"url": "/post/Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq"}}}}]}}}}}, {"backstagePostThreadRenderer": {"post": {"backstagePostRenderer": {"postId": "Ugkx75sQr4VUps3r7yiRsZ2BGlMS3cshrm54", "authorText": {"runs": [{"text": "WoTBlitzGoose"}]}, "contentText": {"runs": [{"text": "-- News of the week --\\n- New tanks added to blitzkit\\n- 12 year seniority reward includes a profile background\\nContent that was planned for Reforged will be released into current blitz."}]}, "publishedTimeText": {"runs": [{"text": "9 hours ago", "navigationEndpoint": {"commandMetadata": {"webCommandMetadata": {"url": "/post/Ugkx75sQr4VUps3r7yiRsZ2BGlMS3cshrm54"}}}}]}}}}}]}}]}}}}]}}};
</script>'''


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


def test_extract_youtube_post_item_from_post_microformat() -> None:
    items = watcher._extract_source_community_items(
        YOUTUBE_POST_HTML,
        {
            'id': 'wotblitzgoose_youtube',
            'url': 'https://www.youtube.com/post/Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq',
            'label': 'WoTBlitzGoose YouTube 社区动态',
        },
    )
    assert len(items) == 1
    item = items[0]
    assert item['id'] == 'community:wotblitzgoose_youtube:Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq'
    assert item['source'] == 'community_bulletin'
    assert item['source_label'] == 'WoTBlitzGoose YouTube 社区动态'
    assert item['url'] == 'https://www.youtube.com/post/Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq'
    assert item['dedupe_key'] == 'url:https://www.youtube.com/post/ugkxpeg4nzrtrwe9cmv_mt1cyhdqlqm0vqpq'
    assert item['published_at'].startswith('2026-06-30T')
    assert 'Alpha Predator Certificate' in item['body']


def test_extract_youtube_posts_page_items_from_backstage_renderers() -> None:
    original_now = watcher._now_dt
    try:
        watcher._now_dt = lambda: datetime.fromisoformat('2026-06-30T19:00:00+00:00')
        items = watcher._extract_source_community_items(
            YOUTUBE_POSTS_HTML,
            {
                'id': 'wotblitzgoose_youtube',
                'url': 'https://www.youtube.com/@WotBlitzGoose/posts',
                'label': 'WoTBlitzGoose YouTube 社区动态',
            },
        )
    finally:
        watcher._now_dt = original_now
    assert len(items) == 2
    assert items[0]['id'] == 'community:wotblitzgoose_youtube:Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq'
    assert items[0]['url'] == 'https://www.youtube.com/post/Ugkxpeg4NzrTRwE9Cmv_MT1CyHdqlQm0VQpq'
    assert items[0]['published_at'].startswith('2026-06-30T14:00:00')
    assert items[1]['id'] == 'community:wotblitzgoose_youtube:Ugkx75sQr4VUps3r7yiRsZ2BGlMS3cshrm54'
    assert items[1]['dedupe_key'] == 'url:https://www.youtube.com/post/ugkx75sqr4vups3r7yirsz2bglms3cshrm54'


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


def test_dedupe_items_collapses_cross_source_football_festival_event() -> None:
    official = {
        'id': 'event:football-festival',
        'source': 'wotblitz_news',
        'title': 'Football Festival Event',
        'description': 'Score HESH Goals and earn Ball Containers.',
        'url': 'https://wotblitz.com/en/news/event/football-festival/',
    }
    community = watcher._extract_community_items(
        FOOTBALL_COMMUNITY_HTML,
        {'id': 'gsn', 'url': 'https://t.me/s/Channel_GSN', 'label': 'GSN Telegram 社区爆料'},
    )[0]
    deduped = watcher._dedupe_items([official, community])
    assert len(deduped) == 1
    assert deduped[0]['id'] == 'event:football-festival'
    assert deduped[0]['dedupe_key'] == 'event:football-festival'


def test_check_once_rebuilds_event_seen_keys_from_legacy_state_items() -> None:
    sent: list[tuple[str, str, dict]] = []
    evaluated: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        state_path.write_text(
            json.dumps(
                {
                    'seen_ids': ['event:football-festival'],
                    'sent_ids': ['event:football-festival'],
                    'items': {
                        'event:football-festival': {
                            'item': {
                                'id': 'event:football-festival',
                                'source': 'wotblitz_news',
                                'title': 'Football Festival Event',
                                'description': 'Score HESH Goals and earn Ball Containers.',
                                'url': 'https://wotblitz.com/en/news/event/football-festival/',
                            }
                        }
                    },
                },
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
        original_cfg = watcher._cfg
        original_fetch = watcher._fetch_url
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        original_client = watcher.get_snowluma_client
        original_today = watcher._today_date_key
        try:
            watcher._today_date_key = lambda: '2026-07-03'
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
            watcher._fetch_url = lambda url, timeout=20: FOOTBALL_COMMUNITY_HTML if 't.me' in url else FEED_HTML.replace('widgets', 'widgets_empty').replace('"widgets_empty":[', '"widgets":[],"unused":[')
            watcher._evaluate_with_qqma = lambda article, cfg: evaluated.append(str(article.get('id'))) or {
                'should_forward': True,
                'confidence': 0.95,
                'reason': 'would forward',
                'message_zh': 'would send',
            }
            watcher.send_group_text = lambda gid, text, **kwargs: sent.append((gid, text, kwargs)) or {'success': True, 'message_id': '9401'}
            watcher.get_snowluma_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            state_after = watcher._read_json(state_path, {})
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_snowluma_client = original_client
            watcher._today_date_key = original_today
    assert result['new_items'] == 0
    assert result['sent'] == 0
    assert evaluated == []
    assert sent == []
    assert 'event:football-festival' in state_after['seen_keys']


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
        original_client = watcher.get_snowluma_client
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
            watcher.get_snowluma_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: essences.append(str(mid)) or {'ok': True, 'status_code': 200, 'body': {'retcode': 0}}})()
            result = watcher.check_once()
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_snowluma_client = original_client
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
        original_client = watcher.get_snowluma_client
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
            watcher.get_snowluma_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: essences.append(str(mid)) or {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            state_after = watcher._read_json(state_path, {})
            second = watcher.check_once()
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_snowluma_client = original_client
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
        original_client = watcher.get_snowluma_client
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
            watcher.get_snowluma_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: essence_calls.append(str(mid)) or {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            state_after = watcher._read_json(state_path, {})
            second = watcher.check_once()
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_snowluma_client = original_client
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


def test_check_once_routes_youtube_post_through_same_qqma_and_send_path_once() -> None:
    sent: list[tuple[str, str, dict]] = []
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        original_cfg = watcher._cfg
        original_fetch = watcher._fetch_url
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        original_client = watcher.get_snowluma_client
        original_today = watcher._today_date_key
        original_now = watcher._now_dt
        try:
            watcher._today_date_key = lambda: '2026-06-30'
            watcher._now_dt = lambda: datetime.fromisoformat('2026-06-30T19:00:00+00:00')
            watcher._cfg = lambda: {
                'enabled': True,
                'feed_url': 'https://wotblitz.com/en/news/',
                'base_url': 'https://wotblitz.com',
                'community_enabled': True,
                'community_sources': [
                    {
                        'id': 'wotblitzgoose_youtube',
                        'url': 'https://www.youtube.com/@WotBlitzGoose/posts',
                        'label': 'WoTBlitzGoose YouTube 社区动态',
                    }
                ],
                'target_group_ids': ['111840729'],
                'worker_endpoint': 'http://127.0.0.1:18916/generate',
                'min_confidence': 0.75,
                'max_new_items_per_run': 1,
                'only_publish_date_today': True,
                'state_path': state_path,
            }
            watcher._fetch_url = lambda url, timeout=20: YOUTUBE_POSTS_HTML if 'youtube.com/@WotBlitzGoose/posts' in url else FEED_HTML.replace('widgets', 'widgets_empty').replace('"widgets_empty":[', '"widgets":[],"unused":[')
            watcher._evaluate_with_qqma = lambda article, cfg: {
                'should_forward': True,
                'confidence': 0.95,
                'reason': 'YouTube 社区爆料',
                'message_zh': f"要点：12周年奖励箱包含高级账号、金币、全局经验和证书选择。\n原文链接：{article['url']}",
            }
            watcher.send_group_text = lambda gid, text, **kwargs: sent.append((gid, text, kwargs)) or {'success': True, 'message_id': '9301'}
            watcher.get_snowluma_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            second = watcher.check_once()
            third = watcher.check_once()
            state_after = watcher._read_json(state_path, {})
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_snowluma_client = original_client
            watcher._today_date_key = original_today
            watcher._now_dt = original_now
    assert result['sent'] == 1
    assert second['sent'] == 1
    assert third['sent'] == 0
    assert len(sent) == 2
    assert sent[0][0] == '111840729'
    assert sent[0][1].startswith('【WoT Blitz 社区爆料】12 Year Reward crate:')
    assert '12周年奖励箱' in sent[0][1]
    assert state_after['seen_keys'] == [
        'url:https://www.youtube.com/post/ugkx75sqr4vups3r7yirsz2bglms3cshrm54',
        'url:https://www.youtube.com/post/ugkxpeg4nzrtrwe9cmv_mt1cyhdqlqm0vqpq',
    ]


def test_check_once_skips_non_today_items_before_qqma_and_send() -> None:
    sent: list[tuple[str, str, dict]] = []
    evaluated: list[str] = []
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        original_cfg = watcher._cfg
        original_fetch = watcher._fetch_url
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        original_client = watcher.get_snowluma_client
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
            watcher.get_snowluma_client = lambda: type('Client', (), {'set_essence_msg': lambda _self, mid: {'ok': True, 'status_code': 200}})()
            result = watcher.check_once()
            state = watcher._read_json(state_path, {})
        finally:
            watcher._cfg = original_cfg
            watcher._fetch_url = original_fetch
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
            watcher.get_snowluma_client = original_client
            watcher._today_date_key = original_today
    assert result['sent'] == 0
    assert result['date_eligible_items'] == 0
    assert result['date_skipped_items'] == 3
    assert sent == []
    assert evaluated == []
    skipped = state.get('items', {})
    assert skipped['community:gsn:1084']['skipped_reason'] == 'publish_date_not_today:2026-05-22'


def test_check_once_retries_worker_failure_before_marking_item_seen() -> None:
    sent: list[str] = []
    evaluations: list[str] = []
    item = {
        'id': 'community:gsn:retryable',
        'source': 'community_bulletin',
        'title': 'Retryable community bulletin',
        'description': 'Retry this after a transient worker failure.',
        'body': 'Retry this after a transient worker failure.',
        'url': 'https://t.me/Channel_GSN/retryable',
        'published_at': '2026-06-02T13:35:02+00:00',
    }
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'state.json'
        original_cfg = watcher._cfg
        original_collect = watcher._collect_items
        original_eval = watcher._evaluate_with_qqma
        original_send = watcher.send_group_text
        try:
            watcher._cfg = lambda: {
                'enabled': True,
                'target_group_ids': ['1072756612', '1051881741'],
                'min_confidence': 0.75,
                'max_new_items_per_run': 1,
                'review_retry_max_attempts': 3,
                'only_publish_date_today': False,
                'state_path': state_path,
            }
            watcher._collect_items = lambda _cfg: [item]

            def evaluate(_article, _cfg):
                evaluations.append('called')
                if len(evaluations) == 1:
                    return {'_worker_ok': False, 'error_type': 'TemporaryWorkerError', 'error_message': 'retry me'}
                return {'_worker_ok': True, 'should_forward': True, 'confidence': 0.95, 'message_zh': 'worker recovered'}

            watcher._evaluate_with_qqma = evaluate
            watcher.send_group_text = lambda gid, *_args, **_kwargs: sent.append(gid) or {'success': True, 'message_id': f'msg-{gid}'}
            first = watcher.check_once()
            after_first = watcher._read_json(state_path, {})
            second = watcher.check_once()
            after_second = watcher._read_json(state_path, {})
        finally:
            watcher._cfg = original_cfg
            watcher._collect_items = original_collect
            watcher._evaluate_with_qqma = original_eval
            watcher.send_group_text = original_send
    assert first['sent'] == 0
    assert first['processed'][0]['retry_pending'] is True
    assert 'community:gsn:retryable' not in after_first.get('seen_ids', [])
    assert after_first['review_retry_counts']['community:gsn:retryable'] == 1
    assert second['sent'] == 2
    assert sent == ['1072756612', '1051881741']
    assert 'community:gsn:retryable' in after_second.get('seen_ids', [])
    assert 'community:gsn:retryable' not in after_second.get('review_retry_counts', {})


def run() -> dict:
    test_extract_feed_items_from_official_context()
    test_extract_community_items_from_telegram_public_page()
    test_extract_youtube_post_item_from_post_microformat()
    test_extract_youtube_posts_page_items_from_backstage_renderers()
    test_dedupe_items_collapses_same_title_before_send_path()
    test_dedupe_items_collapses_cross_source_football_festival_event()
    test_check_once_rebuilds_event_seen_keys_from_legacy_state_items()
    test_qqma_prompt_has_single_source_semantic_owner()
    test_build_forward_message_uses_watcher_owned_source_title()
    test_check_once_routes_new_item_through_qqma_before_group_send()
    test_check_once_routes_community_item_through_same_qqma_and_send_path()
    test_check_once_routes_youtube_post_through_same_qqma_and_send_path_once()
    test_check_once_skips_non_today_items_before_qqma_and_send()
    test_check_once_retries_worker_failure_before_marking_item_seen()
    return {'passed': True}


if __name__ == '__main__':
    print(run())
