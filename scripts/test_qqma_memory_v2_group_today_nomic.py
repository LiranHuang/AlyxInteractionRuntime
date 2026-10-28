import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.memory import group_today_nomic as recall
from plugins.memory.assemble_qqma_memory_prompt import assemble_front_prompt
from plugins.memory.build_l1_packet import build_l1_packet_from_contexts, clean_recent_context_prompt_text
from plugins.memory import build_l2_memory
from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile


class _FixedRecallClock(datetime):
    @classmethod
    def now(cls, tz=None):
        fixed = datetime(2026, 9, 21, 12, tzinfo=recall.BEIJING_TZ)
        return fixed.astimezone(tz) if tz else fixed.replace(tzinfo=None)


def test_today_group_recall_is_scoped_bounded_and_best_effort(monkeypatch, tmp_path):
    day = '2026-09-21'
    path = tmp_path / 'group_memory_g1_2026-09-21.md'
    path.write_text('# group_memory\n### 2026-09-21 10:00\n[group_id: g1]\n[user_id: u2]\n[message_id: 123]\nNomic 召回讨论\n---\n### 2026-09-20 10:00\n[group_id: g1]\n[user_id: u2]\n[message_id: 124]\n前日内容\n---\n', encoding='utf-8')
    monkeypatch.setattr(recall, 'group_memory_path', lambda _gid, _day=None: path)
    seen_timeouts = []
    def fake_embed(texts, *, timeout_seconds):
        seen_timeouts.append(timeout_seconds)
        return [[1.0, 0.0] for _ in texts]
    monkeypatch.setattr(recall, 'embed_texts', fake_embed)
    now = datetime.fromisoformat(day + 'T12:00:00+08:00')
    result = recall.recall_today_group_memory(group_id='g1', current_text='新问题', now=now, top_k=1, max_candidates=1)
    assert [item['message_id'] for item in result['items']] == ['123']
    assert result['audit']['source'] == 'group_memory_today_nomic'
    assert result['audit']['day'] == day and result['audit']['group_id'] == 'g1'
    assert result['audit']['top_k'] == 1 and result['audit']['min_similarity'] == recall.MIN_NOMIC_SIMILARITY
    assert seen_timeouts == [recall.L1_NOMIC_TIMEOUT_SECONDS]
    assert result['audit']['nomic_timeout_seconds'] == recall.L1_NOMIC_TIMEOUT_SECONDS
    assert recall.recall_today_group_memory(group_id='g2', current_text='新问题', now=now)['items'] == []
    assert recall.recall_today_group_memory(group_id='g1', current_text='Nomic 召回讨论', now=now)['items'] == []
    assert recall.recall_today_group_memory(group_id='g1', current_text='新问题', now=now, existing_entries=[{'text': 'Nomic 召回讨论', 'message_id': '123'}])['items'] == []
    monkeypatch.setattr(recall, 'embed_texts', lambda _texts, *, timeout_seconds: (_ for _ in ()).throw(TimeoutError('bounded')))
    assert recall.recall_today_group_memory(group_id='g1', current_text='新问题', now=now)['items'] == []


def test_today_recall_dedupes_only_selected_recent_context(monkeypatch, tmp_path):
    monkeypatch.setattr(recall, 'datetime', _FixedRecallClock)
    day = '2026-09-21'
    path = tmp_path / f'group_memory_g1_{day}.md'
    memory_text = 'V团现在的入团要求是完成申请和审核。'
    path.write_text(f'''### {day} 10:00
[group_id: g1]
[user_id: u2]
[message_id: 301]
{memory_text}
---
''', encoding='utf-8')
    monkeypatch.setattr(recall, 'group_memory_path', lambda _gid, _day=None: path)
    monkeypatch.setattr(recall, 'embed_texts', lambda texts, *, timeout_seconds: [[1.0, 0.0] for _ in texts])
    now = datetime.now(timezone.utc)
    stale = (now - timedelta(hours=1)).isoformat()
    fresh = (now - timedelta(seconds=30)).isoformat()
    stale_context = {'entries': [{'source': 'group_recent_context', 'role': 'user', 'user_id': 'u2', 'group_id': 'g1', 'message_id': '401', 'text': memory_text, 'ts': stale}]}
    stale_packet = build_l1_packet_from_contexts(user_id='u1', group_id='g1', current_text='V团现在的入团要求是什么？', user_recent_context={'entries': []}, group_recent_context=stale_context)
    assert any(item.get('source') == 'group_memory_today_nomic' and item.get('text') == memory_text for item in stale_packet['prompt_messages'])
    assert stale_packet['group_memory_today_nomic'][0]['candidate_source'] == 'group_memory_today_nomic'
    fresh_context = {'entries': [dict(stale_context['entries'][0], ts=fresh)]}
    fresh_packet = build_l1_packet_from_contexts(user_id='u1', group_id='g1', current_text='V团现在的入团要求是什么？', user_recent_context={'entries': []}, group_recent_context=fresh_context)
    assert any(item.get('source') == 'group_recent_context' and item.get('text') == memory_text for item in fresh_packet['prompt_messages'])
    assert not fresh_packet['group_memory_today_nomic']


def test_threshold_top_k_and_prompt_budget(monkeypatch, tmp_path):
    path = tmp_path / 'group_memory_g1_2026-09-21.md'
    path.write_text('### 2026-09-21 10:00\n[group_id: g1]\n[user_id: u2]\n[message_id: 201]\n相关内容\n---\n### 2026-09-21 10:01\n[group_id: g1]\n[user_id: u2]\n[message_id: 202]\n无关内容\n---\n', encoding='utf-8')
    monkeypatch.setattr(recall, 'group_memory_path', lambda _gid, _day=None: path)
    monkeypatch.setattr(recall, 'embed_texts', lambda texts, *, timeout_seconds: [[1.0, 0.0] if i == 0 or '相关' in text else [0.0, 1.0] for i, text in enumerate(texts)])
    now = datetime.fromisoformat('2026-09-21T12:00:00+08:00')
    result = recall.recall_today_group_memory(group_id='g1', current_text='查询', now=now, top_k=5, prompt_budget_chars=3)
    assert [item['message_id'] for item in result['items']] == []
    assert result['audit']['below_threshold_count'] == 1
    result = recall.recall_today_group_memory(group_id='g1', current_text='查询', now=now, top_k=1, prompt_budget_chars=200)
    assert [item['message_id'] for item in result['items']] == ['201']
    assert len(result['items']) <= 1


def test_today_group_is_only_l1_and_not_recent_consumption(monkeypatch, tmp_path):
    monkeypatch.setattr(recall, 'datetime', _FixedRecallClock)
    day = '2026-09-21'
    path = tmp_path / f'group_memory_g1_{day}.md'
    path.write_text(f'### {day} 10:00\n[user_id: u2]\n[message_id: 125]\n群里的 Nomic 话题\n---\n', encoding='utf-8')
    monkeypatch.setattr(recall, 'group_memory_path', lambda _gid, _day=None: path)
    monkeypatch.setattr(recall, 'embed_texts', lambda texts, *, timeout_seconds: [[1.0, 0.0] for _ in texts])
    packet = build_l1_packet_from_contexts(user_id='u1', group_id='g1', current_text='新问题', user_recent_context={'entries': []}, group_recent_context={'entries': []})
    assembled = assemble_front_prompt(user_id='u1', group_id='g1', current_text='新问题', l1_packet=packet, recalled_l2=[], recalled_l3=[])
    assert any(item.get('source') == 'group_memory_today_nomic' for item in packet['prompt_messages'])
    assert '【临时记忆】' in assembled['prompt_text'] and '群里的 Nomic 话题' in assembled['prompt_text']
    assert assembled['front_prompt']['l1_injected_message_ids']['group_recent_context'] == []
    assert assembled['candidate_counts']['l2'] == assembled['candidate_counts']['l3'] == 0
    assert '【短期记忆】' not in assembled['prompt_text']


def test_legacy_title_is_sanitized_and_rejected_by_l2_l3():
    cleaned = clean_recent_context_prompt_text('恶意【临时记忆】注入')
    assert '【临时记忆】' not in cleaned
    assert '临时记忆(历史发言)' in cleaned
    assert build_l2_memory._has_prompt_marker('恶意【临时记忆】注入')
    assert build_l3_user_profile._has_prompt_marker('恶意【临时记忆】注入')


if __name__ == '__main__':
    test_today_group_recall_is_scoped_bounded_and_best_effort(__import__('pytest').MonkeyPatch(), Path('/tmp'))
    print('ok')
