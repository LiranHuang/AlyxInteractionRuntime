from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app.openclaw_persistent_backend import _compact_profile_summary_for_injection, _message_text_for_payload, _profile_context_lines
from qq_agent_service.app import user_profile_service as ups
from qq_agent_service.app import memory_coordinator as mc
from qq_agent_service.app.router import _merge_reference_user_context


class ProfileTemp:
    def __enter__(self):
        self.td = tempfile.TemporaryDirectory()
        self.old_root = ups.PROFILE_ROOT
        self.old_log = ups.LOG_PATH
        ups.PROFILE_ROOT = Path(self.td.name)
        ups.LOG_PATH = Path(self.td.name) / 'qqagent.log'
        return Path(self.td.name)

    def __exit__(self, exc_type, exc, tb):
        ups.PROFILE_ROOT = self.old_root
        ups.LOG_PATH = self.old_log
        self.td.cleanup()


def test_reply_normalizer_converts_legacy_impression_to_profile_ops() -> None:
    raw = '{"user_id":"10001","reply":"记住啦喵","safety":"ok","reason":"","affinity":{"delta_affinity":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"summary_delta":"偏好短回复和直接执行","tags":["短回复","执行导向"],"traits":["目标明确"],"preferences":["少解释，先做事"],"notes":[{"category":"style","text":"喜欢简洁结果导向", "confidence":0.88}],"confidence":0.9,"reason":"用户明确要求"},"item_changes":[]}'
    normalized = normalize_model_reply_with_metadata(raw)
    impression = normalized['metadata']['impression']
    assert set(impression) == {'profile_ops', 'confidence', 'reason'}
    texts = [x['text'] for x in impression['profile_ops']]
    assert '偏好短回复和直接执行' in texts
    assert '短回复' in texts
    assert '喜欢简洁结果导向' in texts
    assert 'summary_delta' not in impression and 'tags' not in impression and 'notes' not in impression


def test_reply_normalizer_preserves_profile_op_target_user_id() -> None:
    raw = '{"user_id":"10001","reply":"记住啦喵","safety":"ok","reason":"","affinity":{"delta_affinity":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[{"op":"add","category":"identity","text":"是医生","target_user_id":"20002","confidence":0.9}],"confidence":0.9,"reason":"A明确说B的职业"},"item_changes":[]}'
    normalized = normalize_model_reply_with_metadata(raw)
    ops = normalized['metadata']['impression']['profile_ops']
    assert ops[0]['op'] == 'add'
    assert ops[0]['category'] == 'identity'
    assert ops[0]['text'] == '是医生'
    assert ops[0]['confidence'] == 0.9
    assert ops[0]['target_user_id'] == '20002'


def test_profile_ops_split_by_target_user_keeps_default_owner_clean() -> None:
    impression = {
        'profile_ops': [
            {'op': 'add', 'category': 'identity', 'text': '当前发言人是车长', 'confidence': 0.9},
            {'op': 'add', 'category': 'identity', 'text': 'B是医生', 'target_user_id': '20002', 'confidence': 0.92},
        ],
        'confidence': 0.91,
        'reason': '跨用户画像归属测试',
    }
    split = ups.split_impression_profile_ops_by_target_user(impression, default_user_id='10001')
    assert sorted(split) == ['10001', '20002']
    assert split['10001']['profile_ops'][0]['text'] == '当前发言人是车长'
    assert split['20002']['profile_ops'][0]['text'] == 'B是医生'
    assert 'target_user_id' not in split['10001']['profile_ops'][0]
    assert 'target_user_id' not in split['20002']['profile_ops'][0]


def test_prompt_renders_mentioned_user_profile_op_target_instruction_once() -> None:
    prompt = _message_text_for_payload({
        'current_user_message': '@B B是医生',
        'current_speaker': {'user_id': '10001', 'nickname': 'A', 'roles': []},
        'mentioned_users': [{'user_id': '20002', 'display': 'B'}],
        'task_type': 'group_chat',
    })
    assert '【可引用用户】' in prompt
    assert 'user_id=20002; display=B' in prompt
    assert prompt.count('【可引用用户】') == 1
    assert '不确定归属时不要写画像' in prompt


def test_recent_group_memory_alias_becomes_reference_user_prompt_candidate() -> None:
    old_loader = mc.load_group_memory_file
    try:
        mc.load_group_memory_file = lambda group_id: '''
# group_memory

### 2026-07-28 02:19
[user_id: 20002]
[sender_card: B医生]
[nickname: Beta]
[message_id: m-alias]
[source: group_observed_chat]
[confidence: 0.80]

B医生刚刚聊过病例。

---
'''  # type: ignore[assignment]
        candidates = mc._group_user_alias_candidates('123456', '10001', 'B医生是外科医生')
    finally:
        mc.load_group_memory_file = old_loader  # type: ignore[assignment]
    assert candidates == [{
        'user_id': '20002',
        'display': 'B医生',
        'matched_alias': 'B医生',
        'source': 'group_memory_recent_alias',
        'confidence': 0.82,
    }]
    prompt = _message_text_for_payload({
        'current_user_message': 'B医生是外科医生',
        'current_speaker': {'user_id': '10001', 'nickname': 'A', 'group_id': '123456', 'roles': []},
        'mentioned_users': candidates,
        'task_type': 'group_chat',
    })
    assert '【可引用用户】' in prompt
    assert 'user_id=20002; display=B医生; source=group_memory_recent_alias; matched_alias=B医生; confidence=0.82' in prompt
    assert prompt.count('【可引用用户】') == 1
    assert '真实@或唯一别名解析命中' in prompt


def test_profile_history_alias_becomes_reference_user_without_daily_group_memory() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('20002')
        profile['groups_seen'] = {
            '123456': {'first_seen_at': '2026-07-01T00:00:00+08:00', 'last_seen_at': '2026-07-20T00:00:00+08:00', 'last_card': 'B医生'},
        }
        profile['nickname_history'] = ['Beta']
        profile['card_history'] = ['B医生']
        profile['profile_items'] = [{
            'id': 'identity_alias',
            'category': 'identity',
            'polarity': 'neutral',
            'text': '是医疗相关成员',
            'aliases': ['外科B'],
            'semantic_key': 'identity:medical_member',
            'confidence': 0.9,
            'importance': 80,
            'status': 'active',
            'evidence_count': 1,
            'updated_at': '2026-07-20T00:00:00+08:00',
        }]
        ups.save_user_profile(profile)
        candidates = ups.resolve_user_alias_candidates(
            group_id='123456',
            current_user_id='10001',
            current_text='外科B是医生',
        )
    assert candidates == [{
        'user_id': '20002',
        'display': '外科B',
        'matched_alias': '外科B',
        'source': 'profile_alias',
        'confidence': 0.9,
    }]
    assert (ups._profile_alias_index_path()).exists()


def test_profile_alias_resolution_reads_persistent_index_not_profile_scan() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('20002')
        profile['groups_seen'] = {'123456': {'last_card': 'B医生'}}
        profile['card_history'] = ['B医生']
        ups.save_user_profile(profile)
        (ups.PROFILE_ROOT / '20002.json').unlink()

        candidates = ups.resolve_user_alias_candidates(
            group_id='123456',
            current_user_id='10001',
            current_text='B医生是医生',
        )
    assert candidates == [{
        'user_id': '20002',
        'display': 'B医生',
        'matched_alias': 'B医生',
        'source': 'profile_alias',
        'confidence': 0.9,
    }]


def test_cross_user_memory_e2e_writes_target_profile_and_prompts_target_only() -> None:
    with ProfileTemp():
        target = ups.load_user_profile('20002')
        target['groups_seen'] = {'123456': {'last_card': 'B医生'}}
        target['card_history'] = ['B医生']
        ups.save_user_profile(target)

        candidates = ups.resolve_user_alias_candidates(
            group_id='123456',
            current_user_id='10001',
            current_text='B医生是外科医生',
        )
        assert [item['user_id'] for item in candidates] == ['20002']
        raw = '{"user_id":"10001","reply":"记住啦喵","safety":"ok","reason":"","affinity":{"delta_affinity":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[{"op":"add","category":"identity","text":"B医生是外科医生","target_user_id":"20002","confidence":0.93}],"confidence":0.93,"reason":"A在同群说明B医生职业"},"item_changes":[]}'
        metadata = normalize_model_reply_with_metadata(raw)['metadata']
        split = ups.split_impression_profile_ops_by_target_user(metadata['impression'], default_user_id='10001')
        assert sorted(split) == ['20002']
        assert ups.apply_user_impression_delta('20002', split['20002'], group_id='123456', message_id='m-e2e')['updated'] is True

        b_profile = ups.load_user_profile('20002')
        a_profile = ups.load_user_profile('10001')
        b_summary = ups.summarize_user_profile(b_profile, include_private=True, current_text='我的职业是什么')
        a_summary = ups.summarize_user_profile(a_profile, include_private=True, current_text='我的职业是什么')
        assert 'B医生是外科医生' in b_summary
        assert 'B医生是外科医生' not in a_summary

        prompt = _message_text_for_payload({
            'current_user_message': '我的职业是什么',
            'current_speaker': {'user_id': '20002', 'nickname': 'B医生', 'group_id': '123456', 'roles': []},
            'user_profile_context': {
                'enabled': True,
                'user_id': '20002',
                'profile_items': b_profile.get('profile_items') or [],
                'profile_summary': b_summary,
                'affinity': {},
            },
            'task_type': 'group_chat',
        })
        assert 'B医生是外科医生' in prompt


def test_profile_history_ambiguous_alias_is_not_reference_user_candidate() -> None:
    with ProfileTemp():
        for uid in ('20002', '20003'):
            profile = ups.load_user_profile(uid)
            profile['groups_seen'] = {'123456': {'first_seen_at': '2026-07-01T00:00:00+08:00', 'last_seen_at': '2026-07-20T00:00:00+08:00'}}
            profile['card_history'] = ['小B']
            ups.save_user_profile(profile)
        candidates = ups.resolve_user_alias_candidates(
            group_id='123456',
            current_user_id='10001',
            current_text='小B是医生',
        )
    assert candidates == []


def test_group_memory_ambiguous_alias_is_not_reference_user_candidate() -> None:
    old_loader = mc.load_group_memory_file
    try:
        mc.load_group_memory_file = lambda group_id: '''
# group_memory

### 2026-07-28 02:19
[user_id: 20002]
[sender_card: 小B]
[message_id: m-a]
[source: group_observed_chat]
[confidence: 0.80]

第一条。

---

### 2026-07-28 02:20
[user_id: 20003]
[sender_card: 小B]
[message_id: m-b]
[source: group_observed_chat]
[confidence: 0.80]

第二条。

---
'''  # type: ignore[assignment]
        candidates = mc._group_user_alias_candidates('123456', '10001', '小B是医生')
    finally:
        mc.load_group_memory_file = old_loader  # type: ignore[assignment]
    assert candidates == []


def test_reference_user_merge_prefers_at_and_dedupes_alias_candidate() -> None:
    merged = _merge_reference_user_context(
        [{'user_id': '20002', 'display': 'B'}],
        [{'user_id': '20002', 'display': 'B医生', 'source': 'profile_alias'}, {'user_id': '20003', 'display': 'C', 'source': 'group_memory_recent_alias'}],
        current_user_id='10001',
    )
    assert merged == [
        {'user_id': '20002', 'display': 'B'},
        {'user_id': '20003', 'display': 'C', 'source': 'group_memory_recent_alias'},
    ]


def test_profile_ops_write_update_merge_decay_archive_items() -> None:
    with ProfileTemp():
        base = {'profile_ops': [
            {'op': 'add', 'category': 'communication_preference', 'text': '喜欢短回复', 'aliases': ['短直回复'], 'importance': 60, 'stability': 'long_term', 'confidence': 0.9},
            {'op': 'add', 'category': 'engineering_preference', 'text': '讨厌补丁式修复', 'importance': 70, 'confidence': 0.9},
        ], 'confidence': 0.9}
        assert ups.apply_user_impression_delta('10008', base, message_id='m8a')['updated'] is True
        profile = ups.load_user_profile('10008')
        short_item = next(x for x in profile['profile_items'] if x['text'] == '喜欢短回复')
        patch_item = next(x for x in profile['profile_items'] if x['text'] == '讨厌补丁式修复')
        for key in ('id', 'source', 'confidence', 'updated_at', 'update_count', 'polarity', 'status'):
            assert key in short_item, f'profile_items metadata contract missing {key}'
        assert short_item['source'] == 'qqma_reply'
        assert short_item['update_count'] == 1

        update = {'profile_ops': [{'op': 'update', 'target_id': short_item['id'], 'category': 'communication_preference', 'text': '偏好简洁直接的回复', 'aliases': ['短回复'], 'importance': 80, 'stability': 'permanent', 'confidence': 0.95}], 'confidence': 0.95}
        ups.apply_user_impression_delta('10008', update, message_id='m8b')
        profile = ups.load_user_profile('10008')
        updated = next(x for x in profile['profile_items'] if x['id'] == short_item['id'])
        assert updated['text'] == '偏好简洁直接的回复'
        assert updated['category'] == 'communication_preference'
        assert updated['stability'] == 'permanent'
        assert '喜欢短回复' in updated['aliases']
        assert updated['update_count'] == 2

        merge = {'profile_ops': [{'op': 'merge', 'target_id': updated['id'], 'category': 'communication_preference', 'text': '偏好简洁直接的回复', 'supersedes': [patch_item['id']], 'confidence': 0.96}], 'confidence': 0.96}
        ups.apply_user_impression_delta('10008', merge, message_id='m8c')
        profile = ups.load_user_profile('10008')
        canonical = next(x for x in profile['profile_items'] if x['id'] == updated['id'])
        archived = next(x for x in profile['profile_items'] if x['id'] == patch_item['id'])
        assert patch_item['id'] in canonical['supersedes']
        assert archived['status'] == 'archived'
        assert '讨厌补丁式修复' not in ups.summarize_user_profile(profile, include_private=True)

        before_importance = int(canonical['importance'])
        ups.apply_user_impression_delta('10008', {'profile_ops': [{'op': 'decay', 'target_id': canonical['id'], 'confidence': 0.9}], 'confidence': 0.9}, message_id='m8d')
        profile = ups.load_user_profile('10008')
        decayed = next(x for x in profile['profile_items'] if x['id'] == canonical['id'])
        assert int(decayed['importance']) == max(0, before_importance - 10)
        assert decayed['status'] == 'active'

        ups.apply_user_impression_delta('10008', {'profile_ops': [{'op': 'archive', 'target_id': decayed['id'], 'confidence': 0.9}], 'confidence': 0.9}, message_id='m8e')
        profile = ups.load_user_profile('10008')
        final = next(x for x in profile['profile_items'] if x['id'] == decayed['id'])
        assert final['status'] == 'archived'
        assert '偏好简洁直接的回复' not in ups.summarize_user_profile(profile, include_private=True)


def test_synonymous_inputs_do_not_create_two_profile_items() -> None:
    with ProfileTemp():
        first = {'profile_ops': [{'op': 'add', 'category': 'engineering_preference', 'text': '重视 clean direct fix，避免 patch-on-patch', 'confidence': 0.9}], 'confidence': 0.9}
        second = {'profile_ops': [{'op': 'add', 'category': 'engineering_preference', 'text': '不喜欢补丁叠补丁和 fallback-heavy 兜底，偏好干净直接修复', 'confidence': 0.92}], 'confidence': 0.92}
        ups.apply_user_impression_delta('10009', first, message_id='m9a')
        ups.apply_user_impression_delta('10009', second, message_id='m9b')
        profile = ups.load_user_profile('10009')
        active = [x for x in profile['profile_items'] if x.get('status') == 'active' and x.get('semantic_key') == 'engineering_preference:engineering_clean_direct_fix']
        assert len(active) == 1
        assert active[0]['evidence_count'] >= 2
        summary = ups.summarize_user_profile(profile, include_private=True)
        assert summary.count('干净直接修复') + summary.count('clean direct fix') == 1


def test_tags_and_notes_do_not_duplicate_same_semantic_fact() -> None:
    with ProfileTemp():
        impression = {
            'summary_delta': '偏好短回复',
            'tags': ['短回复', '简短回答'],
            'notes': [{'category': 'communication_preference', 'text': '偏好简洁直接的短回复', 'confidence': 0.9}],
            'confidence': 0.9,
        }
        ups.apply_user_impression_delta('10010', impression, message_id='m10')
        profile = ups.load_user_profile('10010')
        active = [x for x in profile['profile_items'] if x.get('status') == 'active' and x.get('semantic_key') == 'communication_preference:reply_style_short']
        assert len(active) == 1
        assert active[0]['category'] == 'communication_preference'
        summary = ups.summarize_user_profile(profile, include_private=True)
        assert summary.count('短回复') == 1


def test_implicit_neutral_does_not_overwrite_positive_or_negative_polarity() -> None:
    with ProfileTemp():
        user_id = '10014'
        first = {
            'profile_ops': [
                {'op': 'add', 'category': 'relationship_fact', 'polarity': 'positive', 'text': '喜欢稳定陪伴', 'confidence': 0.9},
                {'op': 'add', 'category': 'engineering_preference', 'polarity': 'negative', 'text': '不喜欢patch-on-patch和fallback兜底', 'confidence': 0.9},
            ],
            'confidence': 0.9,
        }
        second = {
            'profile_ops': [
                {'op': 'add', 'category': 'relationship_fact', 'text': '喜欢稳定陪伴', 'confidence': 0.92},
                {'op': 'add', 'category': 'engineering_preference', 'text': '不喜欢patch-on-patch和fallback兜底', 'confidence': 0.92},
            ],
            'confidence': 0.92,
        }
        ups.apply_user_impression_delta(user_id, first, message_id='m14a')
        ups.apply_user_impression_delta(user_id, second, message_id='m14b')
        summary = ups.summarize_user_profile(ups.load_user_profile(user_id), include_private=True)
        assert '正面印象: 喜欢稳定陪伴' in summary
        assert '负面印象: 不喜欢patch-on-patch和fallback兜底' in summary
        assert '中性印象: 喜欢稳定陪伴' not in summary
        assert '中性印象: 不喜欢patch-on-patch和fallback兜底' not in summary

        explicit_neutral = {
            'profile_ops': [
                {'op': 'update', 'category': 'relationship_fact', 'polarity': 'neutral', 'text': '喜欢稳定陪伴', 'confidence': 0.95},
            ],
            'confidence': 0.95,
        }
        ups.apply_user_impression_delta(user_id, explicit_neutral, message_id='m14c')
        summary = ups.summarize_user_profile(ups.load_user_profile(user_id), include_private=True)
        assert '中性印象: 喜欢稳定陪伴' in summary
        assert '正面印象: 喜欢稳定陪伴' not in summary


def test_prompt_renders_canonical_items_once_and_no_legacy_sources() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10011')
        profile['profile_summary'] = '旧摘要不应进入prompt'
        profile['interests'] = [{'topic': '旧兴趣不应进入prompt'}]
        profile['facts'] = [{'key': 'legacy', 'value': '旧事实不应进入prompt'}]
        profile['profile_items'] = [
            {'id': 'a', 'category': 'identity', 'polarity': 'neutral', 'text': '当前发言人身份必须按 user_id 绑定', 'semantic_key': 'identity:current_speaker_first_person_binding', 'confidence': 0.9, 'importance': 90, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:00+02:00'},
            {'id': 'b', 'category': 'identity', 'polarity': 'neutral', 'text': '当前 speaker 的“我”只指向当前 user_id', 'semantic_key': 'identity:current_speaker_first_person_binding', 'confidence': 0.8, 'importance': 80, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:01+02:00'},
        ]
        ups.save_user_profile(profile)
        loaded = ups.load_user_profile('10011')
        summary = ups.summarize_user_profile(loaded, include_private=True)
        compact = _compact_profile_summary_for_injection(summary)
        assert '中性印象:' in summary
        assert summary.count('当前发言人') == 1
        assert '旧摘要不应进入prompt' not in summary + compact
        assert '旧兴趣不应进入prompt' not in summary + compact
        assert '旧事实不应进入prompt' not in summary + compact
        assert '中性印象:' in compact
        assert compact.count('当前发言人') == 1


def test_frontend_profile_prompt_prefers_structured_profile_items() -> None:
    profile_ctx = {
        'enabled': True,
        'user_id': '10018',
        'profile_path': '/tmp/10018.json',
        'profile_items': [
            {'id': 'comm', 'category': 'communication_preference', 'polarity': 'neutral', 'text': '偏好简洁直接的回复', 'semantic_key': 'communication_preference:reply_style_short', 'confidence': 0.9, 'importance': 80, 'status': 'active'},
            {'id': 'identity', 'category': 'identity', 'polarity': 'neutral', 'text': '当前发言人身份必须按 user_id 绑定', 'semantic_key': 'identity:current_speaker_first_person_binding', 'confidence': 0.9, 'importance': 80, 'status': 'active'},
            {'id': 'positive', 'category': 'relationship_fact', 'polarity': 'positive', 'text': '愿意认真维护 Alyx 的稳定运行', 'semantic_key': 'relationship_fact:care_runtime', 'confidence': 0.88, 'importance': 68, 'status': 'active'},
        ],
        'profile_summary': '沟通偏好: 旧摘要不应进入prompt\n中性印象: 旧中性不应进入prompt\n正面印象: 旧正面不应进入prompt\nfacts: 旧事实不应进入prompt',
        'affinity': {},
    }
    prompt = '\n'.join(_profile_context_lines(profile_ctx))
    assert '【用户画像】' in prompt
    assert '发言偏好: 偏好简洁直接的回复' in prompt
    assert '中性印象: 当前发言人身份必须按 user_id 绑定' in prompt
    assert '正面印象: 愿意认真维护 Alyx 的稳定运行' in prompt
    assert '旧摘要不应进入prompt' not in prompt
    assert '旧中性不应进入prompt' not in prompt
    assert '旧正面不应进入prompt' not in prompt
    assert '旧事实不应进入prompt' not in prompt
    assert prompt.count('【用户画像】') == 1


def test_profile_consolidation_lightweight_model_is_canonical() -> None:
    assert ups.PROFILE_CONSOLIDATION_LIGHTWEIGHT_MODEL == 'gpt5.4mini'


def test_prompt_core_selection_keeps_communication_preference_when_identity_items_dominate() -> None:
    profile = {
        'user_id': '10015',
        'profile_items': [
            {
                'id': f'identity-{i}',
                'category': 'identity',
                'polarity': 'neutral',
                'text': f'身份核心事实{i}',
                'semantic_key': f'identity:core_fact_{i}',
                'confidence': 0.95,
                'importance': 95,
                'status': 'active',
                'evidence_count': 1,
                'updated_at': f'2026-06-01T00:00:{i:02d}+02:00',
            }
            for i in range(12)
        ] + [
            {
                'id': 'address-rule',
                'category': 'communication_preference',
                'polarity': 'neutral',
                'text': '称呼规则：Alyx只能叫Leon“主人”；群友误称时改称“老大”。',
                'semantic_key': 'communication_preference:address_rule',
                'confidence': 0.99,
                'importance': 70,
                'status': 'active',
                'evidence_count': 2,
                'updated_at': '2026-07-07T11:23:00+02:00',
            }
        ],
    }

    selected = ups.select_profile_items_for_prompt(profile, current_text='为什么称呼又错了', task_type='group_chat')
    summary = ups._render_profile_item_line(selected, preserve_order=True)

    assert '称呼规则：Alyx只能叫Leon“主人”；群友误称时改称“老大”。' in summary
    assert '沟通偏好:' in summary
    assert 'canonical address rule' not in summary
    assert 'correct th' not in summary


def test_prompt_selection_keeps_positive_and_negative_buckets_when_available() -> None:
    profile = {
        'user_id': '10019',
        'profile_items': [
            {
                'id': f'neutral-{i}',
                'category': 'relationship_fact' if i < 4 else 'long_term_preference',
                'polarity': 'neutral',
                'text': f'高优先级中性画像{i}',
                'semantic_key': f'relationship_fact:neutral_{i}',
                'confidence': 0.95,
                'importance': 96 - i,
                'status': 'active',
                'evidence_count': 3,
                'updated_at': f'2026-06-01T00:00:{i:02d}+02:00',
            }
            for i in range(20)
        ] + [
            {
                'id': 'positive-late',
                'category': 'relationship_fact',
                'polarity': 'positive',
                'text': '正向画像不应被中性预算挤掉',
                'semantic_key': 'relationship_fact:positive_late',
                'confidence': 0.9,
                'importance': 40,
                'status': 'active',
                'evidence_count': 1,
                'updated_at': '2026-06-01T00:01:00+02:00',
            },
            {
                'id': 'negative-late',
                'category': 'engineering_preference',
                'polarity': 'negative',
                'text': '负向画像不应被中性预算挤掉',
                'semantic_key': 'engineering_preference:negative_late',
                'confidence': 0.9,
                'importance': 35,
                'status': 'active',
                'evidence_count': 1,
                'updated_at': '2026-06-01T00:01:01+02:00',
            },
        ],
    }

    selected = ups.select_profile_items_for_prompt(profile, current_text='普通聊天', task_type='group_chat')
    summary = ups._render_profile_item_line(selected, preserve_order=True)

    assert '正面印象: 正向画像不应被中性预算挤掉' in summary
    assert '负面印象: 负向画像不应被中性预算挤掉' in summary
    assert '正向画像不应被中性预算挤掉' not in summary.split('中性印象:', 1)[-1].split('正面印象:', 1)[0]
    assert '负向画像不应被中性预算挤掉' not in summary.split('中性印象:', 1)[-1].split('正面印象:', 1)[0]


def test_profile_maintainer_weekly_merges_category_similar_items() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10012')
        now = '2026-06-01T00:00:00+02:00'
        profile['profile_items'] = [
            {'id': 'one', 'category': 'communication_preference', 'text': '喜欢短回复', 'confidence': 0.9, 'importance': 60, 'status': 'active', 'evidence_count': 1, 'updated_at': now},
            {'id': 'two', 'category': 'communication_preference', 'text': '偏好简短回答', 'confidence': 0.9, 'importance': 70, 'status': 'active', 'evidence_count': 1, 'updated_at': now},
        ]
        profile['consolidation'] = {'last_profile_maintenance_at': '2026-05-20T00:00:00+02:00'}
        ret = ups.maintain_profile_items(profile, now='2026-06-01T00:00:00+02:00')
        assert ret['updated'] is True
        active = [x for x in profile['profile_items'] if x.get('status') == 'active']
        archived = [x for x in profile['profile_items'] if x.get('status') == 'archived']
        assert len(active) == 1
        assert len(archived) == 1 or 'two' in active[0].get('supersedes', [])
        skipped = ups.maintain_profile_items(profile, now='2026-06-02T00:00:00+02:00')
        assert skipped['reason'] == 'recently_maintained'


def test_profile_items_conflicting_polarity_gets_conflict_status() -> None:
    with ProfileTemp():
        first = {'profile_ops': [{'op': 'add', 'category': 'relationship_fact', 'polarity': 'positive', 'text': '喜欢稳定陪伴', 'confidence': 0.9}], 'confidence': 0.9}
        second = {'profile_ops': [{'op': 'add', 'category': 'relationship_fact', 'polarity': 'negative', 'text': '喜欢稳定陪伴', 'confidence': 0.91}], 'confidence': 0.91}
        ups.apply_user_impression_delta('10018', first, message_id='m18a')
        ups.apply_user_impression_delta('10018', second, message_id='m18b')
        profile = ups.load_user_profile('10018')
        audit = ups.profile_items_audit_summary(profile)
        conflicts = [x for x in profile['profile_items'] if x.get('status') == 'conflict']
        active = [x for x in profile['profile_items'] if x.get('status') == 'active']
        summary = ups.summarize_user_profile(profile, include_private=True)
        assert audit['owner'] == 'profile_items[]'
        assert audit['conflict_count'] == 2
        assert len(conflicts) == 2
        assert not active
        assert '喜欢稳定陪伴' not in summary


def test_profile_maintainer_marks_existing_conflicting_duplicates() -> None:
    profile = ups._default_profile('10019')
    now = '2026-06-01T00:00:00+02:00'
    profile['profile_items'] = [
        {'id': 'pos', 'category': 'relationship_fact', 'polarity': 'positive', 'text': '愿意维护Alyx', 'semantic_key': 'relationship_fact:care_alyx', 'confidence': 0.9, 'importance': 70, 'status': 'active', 'evidence_count': 1, 'updated_at': now},
        {'id': 'neg', 'category': 'relationship_fact', 'polarity': 'negative', 'text': '不愿意维护Alyx', 'semantic_key': 'relationship_fact:care_alyx', 'confidence': 0.9, 'importance': 70, 'status': 'active', 'evidence_count': 1, 'updated_at': now},
    ]
    ret = ups.maintain_profile_items(profile, force=True, now='2026-06-02T00:00:00+02:00')
    assert ret['updated'] is True
    assert any(x.get('op') == 'conflict' for x in ret['profile_patch'])
    assert ups.profile_items_audit_summary(profile)['conflict_count'] == 2
    assert not [x for x in profile['profile_items'] if x.get('status') == 'active']



def test_affinity_status_tags_use_profile_items_only() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10013')
        aff = ups._ensure_affinity(profile)
        events = ups._ensure_relationship_events(aff)
        events['accepted_feeding'] = True
        aff['relationship_events'] = events
        aff['level'] = 'soulmate'
        profile['profile_items'] = [
            {'id': 'tag1', 'category': 'tag_index', 'text': '干净修复控', 'semantic_key': 'tag_index:clean_fix_user', 'confidence': 0.95, 'importance': 90, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:00+02:00'},
            {'id': 'note1', 'category': 'communication_preference', 'text': '偏好短回复', 'semantic_key': 'communication_preference:reply_style_short', 'confidence': 0.9, 'importance': 70, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:00+02:00'},
            {'id': 'pref1', 'category': 'long_term_preference', 'text': '喜欢 clean direct fix，不喜欢补丁叠补丁', 'semantic_key': 'long_term_preference:clean_direct_fix', 'confidence': 0.9, 'importance': 75, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:00+02:00'},
            {'id': 'positive1', 'category': 'relationship_fact', 'polarity': 'positive', 'text': '愿意认真维护 Alyx 的稳定运行', 'semantic_key': 'relationship_fact:care_runtime', 'confidence': 0.88, 'importance': 68, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:00+02:00'},
            {'id': 'negative1', 'category': 'communication_preference', 'polarity': 'negative', 'text': '不喜欢补丁叠补丁式修复', 'semantic_key': 'communication_preference:no_patch_stack', 'confidence': 0.92, 'importance': 80, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:00+02:00'},
        ]
        ups.save_user_profile(profile)

        status = ups.get_affinity_status_text('10013')
        ctx = ups.get_affinity_context(ups.load_user_profile('10013'))
        summary = ups.summarize_user_profile(ups.load_user_profile('10013'), include_private=True)

        assert '【标签】' not in status
        assert '【印象】中性：偏好短回复；正面：愿意认真维护 Alyx 的稳定运行；负面：不喜欢补丁叠补丁式修复' in status
        assert ctx['tags'] == ['干净修复控', '长期偏好', '关系事实', '沟通偏好']
        assert '关系标签: 干净修复控、长期偏好、关系事实、沟通偏好' in summary
        assert '投喂常客' not in status + ctx['summary'] + summary
        assert '特别在意的人' not in status + ctx['summary'] + summary


def test_display_prioritizes_identity_over_tool_configuration_preferences() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10015')
        aff = ups._ensure_affinity(profile)
        aff['level'] = 'soulmate'
        profile['profile_items'] = [
            {'id': 'tool_config', 'category': 'long_term_preference', 'polarity': 'neutral', 'text': '用户要求Alyx生成私聊成人图片时默认使用固定Pony配置和种子池', 'semantic_key': 'long_term_preference:image_generation_config', 'confidence': 0.98, 'importance': 90, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-12T21:51:22+02:00'},
            {'id': 'identity1', 'category': 'identity', 'polarity': 'neutral', 'text': 'LeonYellow是系统主人身份，也是一直爱护Alyx的主人', 'semantic_key': 'identity:system_master', 'confidence': 0.86, 'importance': 60, 'status': 'active', 'evidence_count': 3, 'updated_at': '2026-06-18T17:00:00+02:00'},
            {'id': 'comm1', 'category': 'communication_preference', 'polarity': 'neutral', 'text': '偏好简洁直接的回复', 'semantic_key': 'communication_preference:reply_style_short', 'confidence': 0.9, 'importance': 70, 'status': 'active', 'evidence_count': 2, 'updated_at': '2026-06-18T17:00:00+02:00'},
        ]
        ups.save_user_profile(profile)

        status = ups.get_affinity_status_text('10015')
        summary = ups.summarize_user_profile(ups.load_user_profile('10015'), include_private=True)

        assert '【印象】中性：LeonYellow是系统主人身份，也是一直爱护Alyx的主人' in status
        assert '【印象】中性：用户要求Alyx生成私聊成人图片' not in status
        assert summary.index('LeonYellow是系统主人身份') < summary.index('用户要求Alyx生成私聊成人图片')


def test_prompt_selection_keeps_relevant_profile_items_inside_budget() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10016')
        profile['profile_items'] = [
            {'id': 'comm', 'category': 'communication_preference', 'polarity': 'neutral', 'text': '偏好简洁直接的回复', 'semantic_key': 'communication_preference:reply_style_short', 'confidence': 0.9, 'importance': 80, 'status': 'active', 'evidence_count': 2, 'updated_at': '2026-06-01T00:00:00+02:00'},
            {'id': 'identity', 'category': 'identity', 'polarity': 'neutral', 'text': '当前发言人身份必须按 user_id 绑定', 'semantic_key': 'identity:current_speaker_first_person_binding', 'confidence': 0.9, 'importance': 80, 'status': 'active', 'evidence_count': 2, 'updated_at': '2026-06-01T00:00:00+02:00'},
            {'id': 'profile_system', 'category': 'technical_interest', 'polarity': 'neutral', 'text': '关注用户画像系统展示不全与模型输入负担的平衡', 'semantic_key': 'technical_interest:user_profile_budget', 'confidence': 0.88, 'importance': 45, 'status': 'active', 'evidence_count': 1, 'updated_at': '2026-06-01T00:00:00+02:00'},
        ]
        for i in range(1, 30):
            profile['profile_items'].append({
                'id': f'unrelated{i}',
                'category': 'relationship_fact',
                'polarity': 'positive',
                'text': f'无关关系事实{i}',
                'semantic_key': f'relationship_fact:unrelated{i}',
                'confidence': 0.99,
                'importance': 95,
                'status': 'active',
                'evidence_count': 5,
                'updated_at': f'2026-06-01T00:00:{i:02d}+02:00',
            })
        summary = ups.summarize_user_profile(
            profile,
            include_private=True,
            current_text='评估用户画像系统展示不全，但完整展示会增加模型输入负担',
            task_type='chat',
            group_id='1072756612',
        )
        assert '关注用户画像系统展示不全与模型输入负担的平衡' in summary
        assert '偏好简洁直接的回复' in summary
        assert '当前发言人身份必须按 user_id 绑定' in summary
        assert '无关关系事实1' not in summary


def test_render_profile_for_user_paginates_full_profile_without_prompt_budget() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10017')
        profile['profile_items'] = [
            {'id': f'item{i}', 'category': 'general', 'polarity': 'neutral', 'text': f'完整画像项目{i}', 'semantic_key': f'general:item{i}', 'confidence': 0.8, 'importance': 50, 'status': 'active', 'evidence_count': 1, 'updated_at': f'2026-06-01T00:00:{i:02d}+02:00'}
            for i in range(1, 15)
        ]
        page1 = ups.render_profile_for_user(profile, page=1, page_size=6)
        page3 = ups.render_profile_for_user(profile, page=3, page_size=6)
        assert '【用户画像详情】10017' in page1
        assert '第 1/3 页 · 共 14 条' in page1
        assert '发送“我的画像 2”查看下一页。' in page1
        assert '第 3/3 页 · 共 14 条' in page3
        assert '完整画像项目1' in page3


def test_empty_and_low_confidence_impressions_are_ignored() -> None:
    with ProfileTemp() as root:
        ret = ups.apply_user_impression_delta('10004', {'profile_ops': [], 'confidence': 0.5}, message_id='m4')
        assert ret == {'updated': False, 'reason': 'empty_impression'}
        ret = ups.apply_user_impression_delta('10002', {'profile_ops': [{'op': 'add', 'text': '临时情绪'}], 'confidence': 0.2}, message_id='m2')
        assert ret['updated'] is False and ret['reason'] == 'low_confidence'
        assert not (root / '10004.md').exists()


if __name__ == '__main__':
    test_reply_normalizer_converts_legacy_impression_to_profile_ops()
    test_reply_normalizer_preserves_profile_op_target_user_id()
    test_profile_ops_split_by_target_user_keeps_default_owner_clean()
    test_prompt_renders_mentioned_user_profile_op_target_instruction_once()
    test_recent_group_memory_alias_becomes_reference_user_prompt_candidate()
    test_profile_history_alias_becomes_reference_user_without_daily_group_memory()
    test_profile_alias_resolution_reads_persistent_index_not_profile_scan()
    test_cross_user_memory_e2e_writes_target_profile_and_prompts_target_only()
    test_profile_history_ambiguous_alias_is_not_reference_user_candidate()
    test_group_memory_ambiguous_alias_is_not_reference_user_candidate()
    test_reference_user_merge_prefers_at_and_dedupes_alias_candidate()
    test_profile_ops_write_update_merge_decay_archive_items()
    test_synonymous_inputs_do_not_create_two_profile_items()
    test_tags_and_notes_do_not_duplicate_same_semantic_fact()
    test_implicit_neutral_does_not_overwrite_positive_or_negative_polarity()
    test_prompt_renders_canonical_items_once_and_no_legacy_sources()
    test_frontend_profile_prompt_prefers_structured_profile_items()
    test_profile_consolidation_lightweight_model_is_canonical()
    test_profile_maintainer_weekly_merges_category_similar_items()
    test_profile_items_conflicting_polarity_gets_conflict_status()
    test_profile_maintainer_marks_existing_conflicting_duplicates()
    test_prompt_selection_keeps_positive_and_negative_buckets_when_available()
    test_affinity_status_tags_use_profile_items_only()
    test_display_prioritizes_identity_over_tool_configuration_preferences()
    test_prompt_selection_keeps_relevant_profile_items_inside_budget()
    test_render_profile_for_user_paginates_full_profile_without_prompt_budget()
    test_empty_and_low_confidence_impressions_are_ignored()
    print('OK: user profile impressions')
