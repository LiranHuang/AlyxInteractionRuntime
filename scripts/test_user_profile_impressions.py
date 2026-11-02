from __future__ import annotations

import tempfile
from pathlib import Path

from alyx_interaction_runtime.app.reply_normalizer import normalize_model_reply_with_metadata
from alyx_interaction_runtime.app.openclaw_persistent_backend import _message_text_for_payload
from plugins.persona_progression import profile_state as ups
from alyx_interaction_runtime.app.router import _merge_reference_user_context


class ProfileTemp:
    def __enter__(self):
        self.td = tempfile.TemporaryDirectory()
        self.old_root = ups.PROFILE_ROOT
        self.old_log = ups.LOG_PATH
        ups.PROFILE_ROOT = Path(self.td.name)
        ups.LOG_PATH = Path(self.td.name) / 'alyx.log'
        return Path(self.td.name)

    def __exit__(self, exc_type, exc, tb):
        ups.PROFILE_ROOT = self.old_root
        ups.LOG_PATH = self.old_log
        self.td.cleanup()


def test_reply_normalizer_rejects_legacy_impression_profile_ops() -> None:
    raw = '{"user_id":"10001","reply":"记住啦喵","safety":"ok","reason":"","affinity":{"delta_affinity":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"summary_delta":"偏好短回复和直接执行","tags":["短回复","执行导向"],"traits":["目标明确"],"preferences":["少解释，先做事"],"notes":[{"category":"style","text":"喜欢简洁结果导向", "confidence":0.88}],"confidence":0.9,"reason":"用户明确要求"},"item_changes":[]}'
    normalized = normalize_model_reply_with_metadata(raw)
    assert 'impression' not in normalized['metadata']


def test_reply_normalizer_rejects_targeted_profile_op() -> None:
    raw = '{"user_id":"10001","reply":"记住啦喵","safety":"ok","reason":"","affinity":{"delta_affinity":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"profile_ops":[{"op":"add","category":"identity","text":"是医生","target_user_id":"20002","confidence":0.9}],"confidence":0.9,"reason":"A明确说B的职业"},"item_changes":[]}'
    normalized = normalize_model_reply_with_metadata(raw)
    assert 'impression' not in normalized['metadata']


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
    assert '不得据此直接修改用户数据' in prompt
    assert 'memory_build_evidence' not in prompt


def test_memory_build_contract_is_injected_only_by_memory_plugin() -> None:
    from plugins.memory.plugin import MemoryPlugin

    speaker = {'user_id': '10001', 'group_id': ''}
    payload = {'current_user_message': '记住我的偏好', 'current_speaker': speaker, 'message_id': '123456'}
    assert 'memory_build_evidence' not in _message_text_for_payload(dict(payload))
    lines = MemoryPlugin._memory_build_lines(payload, speaker)
    payload['plugin_prompt_fragments'] = [{
        'slot': 'memory_build', 'priority': 75, 'lines': lines,
        'owner': 'memory', 'manifest_position': 0,
    }]
    assert _message_text_for_payload(payload).count('memory_build_evidence') == 1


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


def test_cross_user_legacy_impression_cannot_write_target_profile() -> None:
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
        assert 'impression' not in metadata

        b_profile = ups.load_user_profile('20002')
        a_profile = ups.load_user_profile('10001')
        b_summary = ups.summarize_user_profile(b_profile, include_private=True, current_text='我的职业是什么')
        a_summary = ups.summarize_user_profile(a_profile, include_private=True, current_text='我的职业是什么')
        assert 'B医生是外科医生' not in b_summary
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
        assert 'B医生是外科医生' not in prompt
        assert 'profile_summary:' not in prompt
        assert '画像摘要:' not in prompt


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
        assert ups.apply_user_impression_delta('10008', base, message_id='m8a', source='profile_admin_test')['updated'] is True
        profile = ups.load_user_profile('10008')
        short_item = next(x for x in profile['profile_items'] if x['text'] == '喜欢短回复')
        patch_item = next(x for x in profile['profile_items'] if x['text'] == '讨厌补丁式修复')
        for key in ('id', 'source', 'confidence', 'updated_at', 'update_count', 'polarity', 'status'):
            assert key in short_item, f'profile_items metadata contract missing {key}'
        assert short_item['source'] == 'profile_admin_test'
        assert short_item['update_count'] == 1

        update = {'profile_ops': [{'op': 'update', 'target_id': short_item['id'], 'category': 'communication_preference', 'text': '偏好简洁直接的回复', 'aliases': ['短回复'], 'importance': 80, 'stability': 'permanent', 'confidence': 0.95}], 'confidence': 0.95}
        ups.apply_user_impression_delta('10008', update, message_id='m8b', source='profile_admin_test')
        profile = ups.load_user_profile('10008')
        updated = next(x for x in profile['profile_items'] if x['id'] == short_item['id'])
        assert updated['text'] == '偏好简洁直接的回复'
        assert updated['category'] == 'communication_preference'
        assert updated['stability'] == 'permanent'
        assert '喜欢短回复' in updated['aliases']
        assert updated['update_count'] == 2

        merge = {'profile_ops': [{'op': 'merge', 'target_id': updated['id'], 'category': 'communication_preference', 'text': '偏好简洁直接的回复', 'supersedes': [patch_item['id']], 'confidence': 0.96}], 'confidence': 0.96}
        ups.apply_user_impression_delta('10008', merge, message_id='m8c', source='profile_admin_test')
        profile = ups.load_user_profile('10008')
        canonical = next(x for x in profile['profile_items'] if x['id'] == updated['id'])
        archived = next(x for x in profile['profile_items'] if x['id'] == patch_item['id'])
        assert patch_item['id'] in canonical['supersedes']
        assert archived['status'] == 'archived'
        assert '讨厌补丁式修复' not in ups.summarize_user_profile(profile, include_private=True)

        before_importance = int(canonical['importance'])
        ups.apply_user_impression_delta('10008', {'profile_ops': [{'op': 'decay', 'target_id': canonical['id'], 'confidence': 0.9}], 'confidence': 0.9}, message_id='m8d', source='profile_admin_test')
        profile = ups.load_user_profile('10008')
        decayed = next(x for x in profile['profile_items'] if x['id'] == canonical['id'])
        assert int(decayed['importance']) == max(0, before_importance - 10)
        assert decayed['status'] == 'active'

        ups.apply_user_impression_delta('10008', {'profile_ops': [{'op': 'archive', 'target_id': decayed['id'], 'confidence': 0.9}], 'confidence': 0.9}, message_id='m8e', source='profile_admin_test')
        profile = ups.load_user_profile('10008')
        final = next(x for x in profile['profile_items'] if x['id'] == decayed['id'])
        assert final['status'] == 'archived'
        assert '偏好简洁直接的回复' not in ups.summarize_user_profile(profile, include_private=True)


def test_synonymous_inputs_do_not_create_two_profile_items() -> None:
    with ProfileTemp():
        first = {'profile_ops': [{'op': 'add', 'category': 'engineering_preference', 'text': '重视 clean direct fix，避免 patch-on-patch', 'confidence': 0.9}], 'confidence': 0.9}
        second = {'profile_ops': [{'op': 'add', 'category': 'engineering_preference', 'text': '不喜欢补丁叠补丁和 fallback-heavy 兜底，偏好干净直接修复', 'confidence': 0.92}], 'confidence': 0.92}
        ups.apply_user_impression_delta('10009', first, message_id='m9a', source='profile_admin_test')
        ups.apply_user_impression_delta('10009', second, message_id='m9b', source='profile_admin_test')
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
        ups.apply_user_impression_delta('10010', impression, message_id='m10', source='profile_admin_test')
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
        ups.apply_user_impression_delta(user_id, first, message_id='m14a', source='profile_admin_test')
        ups.apply_user_impression_delta(user_id, second, message_id='m14b', source='profile_admin_test')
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
        ups.apply_user_impression_delta(user_id, explicit_neutral, message_id='m14c', source='profile_admin_test')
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
        assert '中性印象:' in summary
        assert summary.count('当前发言人') == 1
        assert '旧摘要不应进入prompt' not in summary
        assert '旧兴趣不应进入prompt' not in summary
        assert '旧事实不应进入prompt' not in summary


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
        ups.apply_user_impression_delta('10018', first, message_id='m18a', source='profile_admin_test')
        ups.apply_user_impression_delta('10018', second, message_id='m18b', source='profile_admin_test')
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




def test_affinity_status_displays_top_ten_ranked_impressions() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10020')
        profile['profile_items'] = [
            {
                'id': f'impression-{rank}',
                'category': 'relationship_fact',
                'text': f'排序印象{rank}',
                'confidence': (100 - rank) / 100,
                'importance': 100 - rank,
                'status': 'active',
                'evidence_count': 1,
                'updated_at': f'2026-06-01T00:00:{rank:02d}+02:00',
            }
            for rank in range(1, 12)
        ]
        ups.save_user_profile(profile)

        status = ups.get_affinity_status_text('10020')
        impression_line = next(line for line in status.splitlines() if line.startswith('【印象】'))

        assert impression_line.count('；') == 9
        for rank in range(1, 11):
            assert f'排序印象{rank}（{(100 - rank) / 100:.2f}）' in impression_line
        assert '排序印象11' not in impression_line
        assert impression_line.index('排序印象1（0.99）') < impression_line.index('排序印象10（0.90）')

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
        assert '不喜欢补丁叠补丁式修复（0.92）' in status
        assert '喜欢 clean direct fix，不喜欢补丁叠补丁（0.90）' in status
        assert '偏好短回复（0.90）' in status
        assert '愿意认真维护 Alyx 的稳定运行（0.88）' in status
        assert '干净修复控' not in status
        assert ctx['tags'] == ['干净修复控', '长期偏好', '关系事实', '沟通偏好']
        assert '关系标签: 干净修复控、长期偏好、关系事实、沟通偏好' in summary
        assert '投喂常客' not in status + ctx['summary'] + summary
        assert '特别在意的人' not in status + ctx['summary'] + summary


def test_display_hides_private_tool_configuration_and_keeps_identity() -> None:
    with ProfileTemp():
        profile = ups.load_user_profile('10015')
        aff = ups._ensure_affinity(profile)
        aff['level'] = 'soulmate'
        profile['profile_items'] = [
            {'id': 'tool_config', 'category': 'long_term_preference', 'polarity': 'neutral', 'text': '用户要求Alyx生成私聊成人图片时默认使用固定Pony配置和种子池', 'semantic_key': 'long_term_preference:image_generation_config', 'confidence': 0.98, 'importance': 90, 'status': 'active', 'affinity_status_visibility': 'hidden', 'evidence_count': 1, 'updated_at': '2026-06-12T21:51:22+02:00'},
            {'id': 'identity1', 'category': 'identity', 'polarity': 'neutral', 'text': 'LeonYellow是系统主人身份，也是一直爱护Alyx的主人', 'semantic_key': 'identity:system_master', 'confidence': 0.86, 'importance': 60, 'status': 'active', 'evidence_count': 3, 'updated_at': '2026-06-18T17:00:00+02:00'},
            {'id': 'comm1', 'category': 'communication_preference', 'polarity': 'neutral', 'text': '偏好简洁直接的回复', 'semantic_key': 'communication_preference:reply_style_short', 'confidence': 0.9, 'importance': 70, 'status': 'active', 'evidence_count': 2, 'updated_at': '2026-06-18T17:00:00+02:00'},
        ]
        ups.save_user_profile(profile)

        status = ups.get_affinity_status_text('10015')
        summary = ups.summarize_user_profile(ups.load_user_profile('10015'), include_private=True)

        assert 'LeonYellow是系统主人身份，也是一直爱护Alyx的主人（0.86）' in status
        assert '用户要求Alyx生成私聊成人图片' not in status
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


def test_qqma_direct_impression_write_is_archived() -> None:
    with ProfileTemp() as root:
        ret = ups.apply_user_impression_delta('10004', {'profile_ops': [], 'confidence': 0.5}, message_id='m4')
        assert ret == {'updated': False, 'reason': 'qqma_direct_profile_write_archived'}
        ret = ups.apply_user_impression_delta('10002', {'profile_ops': [{'op': 'add', 'text': '临时情绪'}], 'confidence': 0.2}, message_id='m2')
        assert ret == {'updated': False, 'reason': 'qqma_direct_profile_write_archived'}
        assert not (root / '10004.md').exists()


if __name__ == '__main__':
    test_reply_normalizer_rejects_legacy_impression_profile_ops()
    test_reply_normalizer_rejects_targeted_profile_op()
    test_profile_ops_split_by_target_user_keeps_default_owner_clean()
    test_prompt_renders_mentioned_user_profile_op_target_instruction_once()
    test_profile_history_alias_becomes_reference_user_without_daily_group_memory()
    test_profile_alias_resolution_reads_persistent_index_not_profile_scan()
    test_cross_user_legacy_impression_cannot_write_target_profile()
    test_profile_history_ambiguous_alias_is_not_reference_user_candidate()
    test_reference_user_merge_prefers_at_and_dedupes_alias_candidate()
    test_profile_ops_write_update_merge_decay_archive_items()
    test_synonymous_inputs_do_not_create_two_profile_items()
    test_tags_and_notes_do_not_duplicate_same_semantic_fact()
    test_implicit_neutral_does_not_overwrite_positive_or_negative_polarity()
    test_prompt_renders_canonical_items_once_and_no_legacy_sources()
    test_profile_consolidation_lightweight_model_is_canonical()
    test_profile_maintainer_weekly_merges_category_similar_items()
    test_profile_items_conflicting_polarity_gets_conflict_status()
    test_profile_maintainer_marks_existing_conflicting_duplicates()
    test_prompt_selection_keeps_positive_and_negative_buckets_when_available()
    test_affinity_status_tags_use_profile_items_only()
    test_display_hides_private_tool_configuration_and_keeps_identity()
    test_prompt_selection_keeps_relevant_profile_items_inside_budget()
    test_render_profile_for_user_paginates_full_profile_without_prompt_budget()
    test_qqma_direct_impression_write_is_archived()
    print('OK: user profile impressions')
