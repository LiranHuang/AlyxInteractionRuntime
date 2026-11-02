#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.economy.state import asset_service, merit_economy
from plugins.economy import cat_feeding
from plugins.persona_progression import profile_state as ups
from alyx_interaction_runtime.app.openclaw_persistent_backend import _message_text_for_payload
from alyx_interaction_runtime.app.reply_normalizer import normalize_model_reply_with_metadata


def _patch_state(root: Path):
    old_profile = (ups.PROFILE_ROOT, ups.LOG_PATH)
    old_assets = (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
    )
    ups.PROFILE_ROOT = root / 'profiles'
    ups.LOG_PATH = root / 'alyx.log'
    asset_service.ASSETS_PATH = root / 'assets.json'
    asset_service.LOCK_PATH = root / 'assets.lock'
    asset_service.LEGACY_WALLETS_PATH = root / 'wallets.json'
    asset_service.LEGACY_WAREHOUSE_PATH = root / 'user_warehouse.json'
    asset_service.LEGACY_ORDERS_PATH = root / 'orders.json'
    merit_economy.ECONOMY_PATH = root / 'economy_accounts.json'
    merit_economy.LOCK_PATH = root / 'economy_accounts.lock'
    return old_profile, old_assets


def _restore_state(old_profile, old_assets) -> None:
    ups.PROFILE_ROOT, ups.LOG_PATH = old_profile
    (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
    ) = old_assets


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        old_profile, old_assets = _patch_state(Path(td))
        try:
            user_id = 'u-writeback-new-profile'
            asset_service.initialize_store()
            asset_service.apply_item_changes(
                user_id,
                adds={'cat_feed:dried_fish': 2},
                source='unit_seed',
                label_fn=cat_feeding.cat_feed_item_label,
                category_fn=cat_feeding.cat_feed_item_category,
            )
            normalized = normalize_model_reply_with_metadata(
                '{"user_id":"u-writeback-new-profile","reply":"记住了喵","safety":"ok","reason":"",'
                '"affinity":{"event_type":"relationship_positive","delta_affinity":1,"delta_trust":2,'
                '"scene_id":"care_support_01","branch_flag":"accepted_care","chapter_progress_delta":4,'
                '"confidence":0.91,"reason_tag":"care_support","reason":"稳定陪伴",'
                '"key_memory":"用户通过稳定陪伴让Alyx记住了一次可靠的照顾"},'
                '"impression":{"profile_ops":[{"op":"add","category":"communication_preference","text":"旧直写路径不得生效","confidence":0.99}],"confidence":0.99},'
                '"memory_build_evidence":{"subject_user_id":"534612161","group_id":"1072756612","evidence_message_ids":["123456"],"confidence":0.9,"reason":"稳定事实进入L2候选"},'
                '"item_changes":[{"item_id":"cat_feed:dried_fish","delta":-1,"reason":"feeding_accepted"}]}'
            )
            metadata = normalized['metadata']
            assert 'impression' not in metadata
            assert metadata['memory_build_evidence']['subject_user_id'] == '534612161'
            affinity = metadata['affinity']
            affinity_ret = ups.apply_affinity_delta(
                user_id=user_id,
                delta=affinity.get('delta_affinity', 0),
                delta_affinity=affinity.get('delta_affinity', 0),
                delta_trust=affinity.get('delta_trust', 0),
                event_type=affinity.get('event_type', 'casual'),
                scene_id=affinity.get('scene_id', ''),
                branch_flag=affinity.get('branch_flag', ''),
                chapter_progress_delta=affinity.get('chapter_progress_delta'),
                confidence=affinity.get('confidence', 0.5),
                reason_tag=affinity.get('reason_tag', 'unclear'),
                reason=affinity.get('reason', ''),
                key_memory=str(affinity.get('key_memory', '') or ''),
                key_memories=affinity.get('key_memories') if isinstance(affinity.get('key_memories'), list) else [],
                message_id='unit-writeback',
            )
            assert affinity_ret.get('updated') is True
            item_ret = cat_feeding.apply_item_changes_from_qqma(user_id, metadata['item_changes'], source='unit_writeback')
            assert item_ret.get('applied') is True

            profile = ups.load_user_profile(user_id)
            prompt = _message_text_for_payload({
                'task_type': 'knowledge_native',
                'current_user_message': '下一轮测试关系',
                'content': '下一轮测试关系',
                'raw_content': '下一轮测试关系',
                'current_speaker': {'user_id': user_id, 'group_id': '', 'nickname': 'Tester'},
                'user_profile_context': {
                    'enabled': True,
                    'user_id': user_id,
                    'profile_items': ups.select_profile_items_for_prompt(profile, current_text='下一轮测试关系', task_type='knowledge_native'),
                    'profile_consolidation_model': ups.PROFILE_CONSOLIDATION_LIGHTWEIGHT_MODEL,
                    'profile_summary': ups.summarize_user_profile(profile, include_private=True),
                    'affinity': ups.get_affinity_context(profile),
                },
                'group_memory_context': {'enabled': False},
                'user_recent_context': {'enabled': False, 'entries': []},
                'group_recent_context': {'enabled': False, 'entries': []},
                'cat_feeding_inventory': cat_feeding.injection_context(user_id),
                'knowledge_context': [],
                'source_facts': [],
                'attachments': [],
            })

            assert '【用户画像】' not in prompt and '【用户好感度】' in prompt
            assert '发言偏好: 偏好短回复和验证证据' not in prompt
            assert '中性印象: 普通军团成员' not in prompt
            assert '正面印象: 喜欢稳定陪伴' not in prompt
            assert '负面印象: 不喜欢patch-on-patch和fallback兜底' not in prompt
            assert '关键记忆=用户通过稳定陪伴让Alyx记住了一次可靠的照顾' in prompt
            assert '记得第一次好感提升' not in prompt
            assert '最近更亲近了一点' not in prompt
            assert 'affinity_level:' not in prompt
            assert '关系=neutral/普通；好感=51；信任=52' in prompt
            assert 'relation_level:' not in prompt
            assert 'affinity_score:' not in prompt
            assert 'relationship_stage:' not in prompt
            assert '语气=自然稳妥，低强度友好' in prompt
            assert 'tone_rule:' not in prompt
            assert '关系评价:' not in prompt
            assert '图片生成:' not in prompt
            assert '普通图片门槛=' not in prompt
            assert '图片生成关系门槛:' not in prompt
            assert '心情: 平稳' not in prompt
            assert '路线: 共通线' not in prompt
            assert '剧情进度:' not in prompt
            assert '章节主线:' not in prompt
            assert '章节动画:' not in prompt
            assert '探索提示:' not in prompt
            assert '猫猫士多店库存: 小鱼干×1' in prompt
            assert '猫猫士多店库存: 小鱼干×1' in prompt
            assert '道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。' in prompt
            assert '【用户画像上下文】' not in prompt
            assert '【猫娘道具库存】' not in prompt
            assert '画像项目:' not in prompt
            assert 'profile_summary:' not in prompt
            assert '画面提示' not in prompt
        finally:
            _restore_state(old_profile, old_assets)
    print('OK: QQMA writeback updates new profile/affinity prompt fields')


if __name__ == '__main__':
    main()
