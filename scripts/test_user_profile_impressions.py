from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app.openclaw_persistent_backend import _compact_profile_summary_for_injection
from qq_agent_service.app import user_profile_service as ups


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

        update = {'profile_ops': [{'op': 'update', 'target_id': short_item['id'], 'category': 'communication_preference', 'text': '偏好简洁直接的回复', 'aliases': ['短回复'], 'importance': 80, 'stability': 'permanent', 'confidence': 0.95}], 'confidence': 0.95}
        ups.apply_user_impression_delta('10008', update, message_id='m8b')
        profile = ups.load_user_profile('10008')
        updated = next(x for x in profile['profile_items'] if x['id'] == short_item['id'])
        assert updated['text'] == '偏好简洁直接的回复'
        assert updated['category'] == 'communication_preference'
        assert updated['stability'] == 'permanent'
        assert '喜欢短回复' in updated['aliases']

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
    test_profile_ops_write_update_merge_decay_archive_items()
    test_synonymous_inputs_do_not_create_two_profile_items()
    test_tags_and_notes_do_not_duplicate_same_semantic_fact()
    test_implicit_neutral_does_not_overwrite_positive_or_negative_polarity()
    test_prompt_renders_canonical_items_once_and_no_legacy_sources()
    test_profile_maintainer_weekly_merges_category_similar_items()
    test_affinity_status_tags_use_profile_items_only()
    test_display_prioritizes_identity_over_tool_configuration_preferences()
    test_prompt_selection_keeps_relevant_profile_items_inside_budget()
    test_render_profile_for_user_paginates_full_profile_without_prompt_budget()
    test_empty_and_low_confidence_impressions_are_ignored()
    print('OK: user profile impressions')
