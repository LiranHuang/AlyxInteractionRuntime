"""【未读群聊消息】里合并转发卡片必须展开成正文。

覆盖三件事：
1. 带 id 的占位符被替换成转发正文；
2. 只有标题、没有 id 的卡片，靠入队时记下的 forward_ids 也能展开；
3. 取不到转发内容时保留原占位符，不能把“发过转发”这件事抹掉。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alyx_interaction_runtime.app import snowluma_forward_records as fr
from plugins.interaction_trigger import runtime as scheduler


def _fake_record(_fid: str, **_kwargs):
    return {
        'ok': True,
        'forward_id': _fid,
        'records': [
            {'sender': '小明', 'user_id': '111', 'time': '', 'text': '第一条内容'},
            {'sender': '小红', 'user_id': '222', 'time': '', 'text': '第二条内容'},
        ],
        'truncated': False,
    }


def test_expand_replaces_id_placeholder(monkeypatch) -> None:
    monkeypatch.setattr(fr, 'fetch_forward_record', _fake_record)
    fr._FORWARD_EXPAND_CACHE.clear()
    out = fr.expand_forward_card_text('[合并转发聊天记录卡片:id=abc123456]')
    assert '【合并转发聊天记录内容】' in out
    assert '小明(111): 第一条内容' in out
    assert '小红(222): 第二条内容' in out
    assert '[合并转发聊天记录卡片' not in out


def test_expand_uses_forward_ids_when_card_carries_only_title(monkeypatch) -> None:
    monkeypatch.setattr(fr, 'fetch_forward_record', _fake_record)
    fr._FORWARD_EXPAND_CACHE.clear()
    out = fr.expand_forward_card_text('[合并转发聊天记录卡片:群聊的聊天记录]', forward_ids=['abc123456'])
    assert '第一条内容' in out
    assert '[合并转发聊天记录卡片' not in out


def test_expand_keeps_placeholder_when_fetch_fails(monkeypatch) -> None:
    monkeypatch.setattr(fr, 'fetch_forward_record', lambda _fid, **_kwargs: {'ok': False, 'records': []})
    fr._FORWARD_EXPAND_CACHE.clear()
    original = '[合并转发聊天记录卡片:id=abc123456]'
    assert fr.expand_forward_card_text(original) == original


def test_multiple_cards_map_by_order_and_exact_id(monkeypatch) -> None:
    calls = []

    def fetch(fid, **kwargs):
        calls.append(fid)
        return {'ok': True, 'records': [{'sender': fid, 'text': fid}]}

    monkeypatch.setattr(fr, 'fetch_forward_record', fetch)
    fr._FORWARD_EXPAND_CACHE.clear()
    text = '[合并转发聊天记录卡片:English title] / [合并转发聊天记录卡片:id=second] / [CQ:forward,id=third]'
    out = fr.expand_forward_card_text(text, forward_ids=['first', 'second', 'third'])
    assert calls == ['first', 'second', 'third']
    assert out.index('first: first') < out.index('second: second') < out.index('third: third')
    assert fr.extract_forward_ids_from_text('[合并转发聊天记录卡片:English title]') == []


def test_ambiguous_titles_remain_while_explicit_card_expands(monkeypatch) -> None:
    calls = []
    monkeypatch.setattr(fr, 'fetch_forward_record', lambda fid, **kw: calls.append(fid) or _fake_record(fid))
    fr._FORWARD_EXPAND_CACHE.clear()
    text = '[合并转发聊天记录卡片:abc123456] [合并转发聊天记录卡片:id=second]'
    out = fr.expand_forward_card_text(text, forward_ids=['second'])
    assert out.startswith('[合并转发聊天记录卡片:abc123456]')
    assert calls == ['second']
    assert '第一条内容' in out


def test_cache_respects_limit_and_max_chars(monkeypatch) -> None:
    calls = []
    def fetch(fid, **kw):
        calls.append(kw['limit'])
        return {'ok': True, 'records': [{'sender': '甲', 'text': '内容' * kw['limit']}]}
    monkeypatch.setattr(fr, 'fetch_forward_record', fetch)
    fr._FORWARD_EXPAND_CACHE.clear()
    text = '[CQ:forward,id=abc123]'
    small = fr.expand_forward_card_text(text, limit=1, max_chars=10)
    large = fr.expand_forward_card_text(text, limit=3, max_chars=100)
    assert small != large and '内容内容内容' in large
    assert fr.expand_forward_card_text(text, limit=3, max_chars=100) == large
    assert calls == [1, 3]


def test_fetch_exception_and_failed_records_are_not_cached(monkeypatch) -> None:
    calls = []
    def fetch(fid, **kw):
        calls.append(fid)
        if len(calls) == 1:
            raise RuntimeError('unavailable')
        if len(calls) == 2:
            return {'ok': False, 'records': [{'text': '不可信'}]}
        return _fake_record(fid)
    monkeypatch.setattr(fr, 'fetch_forward_record', fetch)
    fr._FORWARD_EXPAND_CACHE.clear()
    text = '[CQ:forward,id=abc123]'
    assert fr.expand_forward_card_text(text) == text
    assert fr.expand_forward_card_text(text) == text
    assert '第一条内容' in fr.expand_forward_card_text(text)
    assert len(calls) == 3


def test_recent_context_rows_carry_expanded_forward(monkeypatch) -> None:
    monkeypatch.setattr(fr, 'fetch_forward_record', _fake_record)
    fr._FORWARD_EXPAND_CACHE.clear()
    lines = scheduler._recent_context_prompt_lines('111840729', {
        'batch_id': 'b1',
        'entries': [
            {
                'message_id': '900000000000000001',
                'user_id': '1239258344',
                'username': '某群友',
                'text': '[合并转发聊天记录卡片:群聊的聊天记录]',
                'forward_ids': ['abc123456'],
            },
        ],
    })
    joined = '\n'.join(lines)
    assert joined.startswith('【未读群聊消息】')
    assert '第一条内容' in joined
    assert '[合并转发聊天记录卡片' not in joined


def test_batch_entry_projects_forward_ids(monkeypatch) -> None:
    ctx = scheduler._batch_recent_context({
        'group_id': '111840729',
        'batch_id': 'b1',
        'message_ids': ['900000000000000001'],
        'messages': [
            {
                'message_id': '900000000000000001',
                'user_id': '1239258344',
                'username': '某群友',
                'text': '[合并转发聊天记录卡片:群聊的聊天记录]',
                'forward_ids': ['abc123456'],
                'recorded_at': 1,
            },
        ],
    })
    assert ctx['entries'][0]['forward_ids'] == ['abc123456']
