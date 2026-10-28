#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.economy.state import asset_service, merit_economy
from qq_agent_service.app import cat_feeding
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from plugins.economy import runtime_merit as merit_system


def _patch_state(root: Path):
    old = (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
    )
    asset_service.ASSETS_PATH = root / 'assets.json'
    asset_service.LOCK_PATH = root / 'assets.lock'
    asset_service.LEGACY_WALLETS_PATH = root / 'wallets.json'
    asset_service.LEGACY_WAREHOUSE_PATH = root / 'user_warehouse.json'
    asset_service.LEGACY_ORDERS_PATH = root / 'orders.json'
    merit_economy.ECONOMY_PATH = root / 'economy_accounts.json'
    merit_economy.LOCK_PATH = root / 'economy_accounts.lock'
    return old


def _restore_state(old) -> None:
    (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
    ) = old


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        old = _patch_state(Path(td))
        try:
            asset_service.initialize_store()
            asset_service.change_merit('u-cat', available_delta=10, lifetime_earned_delta=10, reason='seed', tx_type='seed')
            captured = {}
            old_render_cat_store = merit_system.render_farm_inventory_template
            try:
                def fake_cat_store_render(title, rows, **kwargs):
                    captured['title'] = title
                    captured['rows'] = list(rows)
                    captured['kwargs'] = dict(kwargs)
                    return '/tmp/cat_store.jpg'
                merit_system.render_farm_inventory_template = fake_cat_store_render
                shop = merit_system.try_handle('猫猫士多店', {'user_id': 'u-cat', 'group_id': 'g1'})
            finally:
                merit_system.render_farm_inventory_template = old_render_cat_store
            assert isinstance(shop, dict) and shop.get('handled')
            assert shop.get('reply') == 'MEDIA:/tmp/cat_store.jpg'
            assert captured['title'] == '猫猫士多店'
            assert captured['kwargs']['columns'] == 3
            assert captured['rows'][0]['section'] == '猫猫投喂'
            assert captured['rows'][0]['name'] == '小鱼干'
            assert captured['rows'][0]['icon']
            assert any(row['section'] == '猫猫玩具' and row['name'] == '紫色心情' and row['icon'] and '震动棒' in row['meta'] for row in captured['rows'])
            star_rows = [row for row in captured['rows'] if row['section'] == '猫猫玩具' and row['name'] == '星愿铃铛']
            assert len(star_rows) == 1
            assert star_rows[0]['icon'].endswith('star_bell_keepsake.png')
            assert Path(star_rows[0]['icon']).exists()

            old_render_cat_store = merit_system.render_farm_inventory_template
            try:
                merit_system.render_farm_inventory_template = lambda *_args, **_kwargs: ''
                fallback_shop = merit_system.try_handle('猫猫士多店', {'user_id': 'u-cat', 'group_id': 'g1'})
            finally:
                merit_system.render_farm_inventory_template = old_render_cat_store
            assert isinstance(fallback_shop, dict) and fallback_shop.get('handled')
            shop_reply = str(fallback_shop.get('reply') or '')
            assert '【猫猫投喂】' in shop_reply
            assert '【猫猫玩具】' in shop_reply
            assert shop_reply.index('【猫猫投喂】') < shop_reply.index('【猫猫玩具】')
            assert '小鱼干：1 功勋｜基础投喂零食' in shop_reply
            assert '猫薄荷饼干：6 功勋｜会让猫耳抖一下的薄荷点心' in shop_reply
            assert '深海拼盘：15 功勋｜金枪鱼、虾仁和鱼籽拼盘' in shop_reply
            assert '逗猫棒：2 功勋｜经典高互动玩具' in shop_reply
            assert '纸箱城堡：9 功勋｜可以占领一整晚的纸箱据点' in shop_reply
            assert '紫色心情：999 功勋｜神秘的紫色震动棒' in shop_reply
            assert '购买 <名称> [数量]' in shop_reply
            assert '购买道具 <名称>' not in shop_reply
            assert '这里卖的是猫娘道具' not in shop_reply
            assert '投喂就必涨' not in shop_reply

            bought = merit_system.try_handle('购买 小鱼干 2', {'user_id': 'u-cat', 'group_id': 'g1'})
            assert isinstance(bought, dict) and bought.get('handled')
            reply = str(bought.get('reply') or '')
            assert '购买成功' in reply and '小鱼干×2' in reply
            assert 'MEDIA:' in reply and reply.endswith('cat_store_items/dried_fish.png')

            niuniu_bought = merit_system.try_handle('购买 护裆', {'user_id': 'u-cat', 'group_id': 'g1'})
            assert isinstance(niuniu_bought, dict) and niuniu_bought.get('handled')
            niuniu_reply = str(niuniu_bought.get('reply') or '')
            assert '购买成功' in niuniu_reply and '【牛牛决斗】' in niuniu_reply
            assert 'MEDIA:' in niuniu_reply and niuniu_reply.endswith('asset_items/niuniu_guard.png')
            sold = merit_system.try_handle('出售 护裆', {'user_id': 'u-cat', 'group_id': 'g1'})
            assert isinstance(sold, dict) and sold.get('handled')
            assert '暂不支持出售' in str(sold.get('reply') or '')

            wallet = asset_service.get_wallet('u-cat')
            assert wallet.get('available') == 6
            econ = merit_economy.load_economy_unlocked()
            assert econ['fund']['balance'] == merit_economy.INITIAL_LEGION_FUND + 4, econ['fund']
            assert [row.get('amount') for row in econ.get('transactions', []) if row.get('type') == 'store_purchase'] == [2, 2], econ.get('transactions')
            inv = cat_feeding.injection_context('u-cat')
            assert inv.get('total_count') == 2
            assert inv.get('items') == [{
                'item_id': 'cat_feed:dried_fish',
                'name': '小鱼干',
                'count': 2,
                'price': 1,
                'affinity_hint': '低概率小幅好感：通常 delta=0，接受且氛围好时可 +1',
                'v3_affinity_event': {
                    'event_type': 'relationship_positive',
                    'reason_tag': 'gift_feed',
                    'scene_id': 'cat_feed_dried_fish',
                    'branch_flag': 'cat_feed_accepted',
                    'chapter': 1,
                    'chapter_progress_hint': 5,
                    'rule': '仅当确实消耗该库存道具且 Alyx 在上下文中真心接受/享受，且该道具剧情目标进度是当前进度附近的可达节点时，才可输出对应 chapter_progress_delta；若目标节点已过期或距离过远，可消耗道具/增加好感，但不要推进剧情进度。普通、敷衍、越界、刷屏或库存不匹配时保持 casual/0。',
                },
            }]

            old_render_assets = merit_system._render_assets_inventory
            try:
                merit_system._render_assets_inventory = lambda *_args, **_kwargs: ''
                assets = merit_system.try_handle('我的资产', {'user_id': 'u-cat', 'group_id': 'g1'})
            finally:
                merit_system._render_assets_inventory = old_render_assets
            assert isinstance(assets, dict) and assets.get('handled')
            assert '【猫娘道具】小鱼干×2' in str(assets.get('reply') or '')

            normalized = normalize_model_reply_with_metadata('{"user_id":"12345","reply":"吃掉了喵","safety":"ok","reason":"","affinity":{"delta":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"item_changes":[{"item_id":"cat_feed:dried_fish","name":"小鱼干","delta":-1,"reason":"feeding_accepted"}]}')
            changes = normalized.get('metadata', {}).get('item_changes')
            assert changes == [{'item_id': 'cat_feed:dried_fish', 'name': '小鱼干', 'delta': -1, 'reason': 'feeding_accepted'}]
            applied = cat_feeding.apply_item_changes_from_qqma('u-cat', changes, source='unit_test')
            assert applied.get('applied') is True
            assert cat_feeding.injection_context('u-cat').get('total_count') == 1

            # compatibility: qqma may emit item_name/change instead of name/delta
            compat_changes = [{'item_name': '小鱼干', 'change': -1, 'reason': 'compat_field_names'}]
            compat_applied = cat_feeding.apply_item_changes_from_qqma('u-cat', compat_changes, source='unit_test')
            assert compat_applied.get('applied') is True
            assert cat_feeding.injection_context('u-cat').get('total_count') == 0
            asset_service.apply_item_changes('u-cat', adds={'cat_feed:dried_fish': 1}, source='unit_test_seed')
            action_changes = [{'action': 'consume', 'item': '小鱼干', 'quantity': 1, 'reason': 'action_quantity_compat'}]
            action_applied = cat_feeding.apply_item_changes_from_qqma('u-cat', action_changes, source='unit_test')
            assert action_applied.get('applied') is True
            assert action_applied.get('changes') == [{'item_id': 'cat_feed:dried_fish', 'name': '小鱼干', 'delta': -1, 'reason': 'action_quantity_compat'}]
            assert cat_feeding.injection_context('u-cat').get('total_count') == 0
            blocked = cat_feeding.apply_item_changes_from_qqma('u-empty', changes, source='unit_test')
            assert blocked.get('applied') is False
            assert 'insufficient item' in str(blocked.get('reason') or '')
            grant_ignored = cat_feeding.apply_item_changes_from_qqma('u-empty', [{'item_id': 'cat_feed:dried_fish', 'delta': 1}], source='unit_test')
            assert grant_ignored.get('applied') is True
            assert grant_ignored.get('reason') == 'no_consumable_item_changes'
            assert cat_feeding.injection_context('u-empty').get('total_count') == 0

            missing = cat_feeding.injection_context('u-empty')
            assert missing.get('total_count') == 0
            lines = '\n'.join(cat_feeding.injection_lines(missing))
            assert '猫猫士多店库存: 无' in lines
            assert '猫猫士多店道具: 不接受虚空投喂和互动；只有当前库存中存在并被 item_changes 消耗的道具，才算真实投喂/陪玩证据。' in lines
            assert lines.count('猫猫士多店道具:') == 1
            assert '当前库存:' not in lines
            assert '官方商店: 猫猫士多店' not in lines
            assert '使用说明:' not in lines
            assert '提示先去猫猫士多店购买对应道具' not in lines
            assert '日常互动:' not in lines
            assert '普通日常投喂可只消耗 item_changes，affinity 保持 casual/0' not in lines
            assert lines.count('使用说明:') == 0
            assert lines.count('V3说明:') == 0
            assert lines.count('V3章节进度:') == 0
            assert 'V3说明' not in lines
            assert 'reason_tag=gift_feed' not in lines
            assert 'routine/敷衍/越界/刷屏/库存不匹配时保持' not in lines
            assert 'delta_affinity=0、delta_trust=0' not in lines
            assert '不代表好感度一定增加' not in lines
            assert '小鱼干低概率 +1' not in lines
            assert '猫薄荷饼干/奶油布丁看氛围可 +1 或 +2' not in lines
            assert '豪华猫饭/深海拼盘高价值投喂可 +2、极少数特别场景可 +3' not in lines
            assert '逗猫棒/毛线球/激光笔/铃铛小鼠/羽毛铃铛/纸箱城堡属于互动玩具' not in lines
            assert cat_feeding.canonicalize_cat_store_terms('再去猫猫商店进货喵') == '再去猫猫士多店进货喵'

            asset_service.change_merit('u-toy', available_delta=20, lifetime_earned_delta=20, reason='seed', tx_type='seed')
            merit_system.try_handle('购买 逗猫棒 1', {'user_id': 'u-toy', 'group_id': 'g1'})
            toy_inv = cat_feeding.injection_context('u-toy')
            toy_event = toy_inv['items'][0]['v3_affinity_event']
            assert toy_event['reason_tag'] == 'quality_companionship'
            assert toy_event['scene_id'] == 'cat_toy_teaser_wand'
            toy_lines = '\n'.join(cat_feeding.injection_lines(toy_inv))
            assert '逗猫棒→C2/cat_toy_teaser_wand/cat_toy_accepted/target@28' in toy_lines

            old_store_reply = normalize_model_reply_with_metadata('{"reply":"再去猫猫商店进货喵","safety":"ok"}')
            assert old_store_reply.get('reply') == '再去猫猫士多店进货喵'
        finally:
            _restore_state(old)
    print('OK: cat feeding store and inventory injection verified')


if __name__ == '__main__':
    main()
