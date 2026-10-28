#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from plugins.economy.state import asset_service, merit_economy
from plugins.economy import cat_feeding
from qq_agent_service.app import qqma_session_mirror
from plugins.persona_progression import profile_state as ups


def _patch_state(root: Path):
    old = {
        'asset_paths': (
            asset_service.ASSETS_PATH,
            asset_service.LOCK_PATH,
            asset_service.LEGACY_WALLETS_PATH,
            asset_service.LEGACY_WAREHOUSE_PATH,
            asset_service.LEGACY_ORDERS_PATH,
        ),
        'economy_paths': (
            merit_economy.ECONOMY_PATH,
            merit_economy.LOCK_PATH,
        ),
        'profile_paths': (
            ups.MEMORY_ROOT,
            ups.PROFILE_ROOT,
            ups.ARCHIVE_ROOT,
            ups.LOG_PATH,
        ),
        'mirror_hooks': (
            qqma_session_mirror._post_json,
            qqma_session_mirror.send_private_reply,
            qqma_session_mirror.update_route_cursor,
            qqma_session_mirror.extend_route_observe_window,
            qqma_session_mirror.complete_route_runs,
            qqma_session_mirror.claim_route_delivery_signature,
            qqma_session_mirror.release_route_delivery_signature,
        ),
    }
    asset_service.ASSETS_PATH = root / 'assets.json'
    asset_service.LOCK_PATH = root / 'assets.lock'
    asset_service.LEGACY_WALLETS_PATH = root / 'wallets.json'
    asset_service.LEGACY_WAREHOUSE_PATH = root / 'user_warehouse.json'
    asset_service.LEGACY_ORDERS_PATH = root / 'orders.json'
    merit_economy.ECONOMY_PATH = root / 'economy_accounts.json'
    merit_economy.LOCK_PATH = root / 'economy_accounts.lock'
    ups.MEMORY_ROOT = root / 'memory'
    ups.PROFILE_ROOT = ups.MEMORY_ROOT / 'user_profile_v2'
    ups.ARCHIVE_ROOT = ups.MEMORY_ROOT / 'archive/user_profile_v2'
    ups.LOG_PATH = root / 'qqagent.log'
    return old


def _restore_state(old) -> None:
    (
        asset_service.ASSETS_PATH,
        asset_service.LOCK_PATH,
        asset_service.LEGACY_WALLETS_PATH,
        asset_service.LEGACY_WAREHOUSE_PATH,
        asset_service.LEGACY_ORDERS_PATH,
    ) = old['asset_paths']
    (
        merit_economy.ECONOMY_PATH,
        merit_economy.LOCK_PATH,
    ) = old['economy_paths']
    (
        ups.MEMORY_ROOT,
        ups.PROFILE_ROOT,
        ups.ARCHIVE_ROOT,
        ups.LOG_PATH,
    ) = old['profile_paths']
    (
        qqma_session_mirror._post_json,
        qqma_session_mirror.send_private_reply,
        qqma_session_mirror.update_route_cursor,
        qqma_session_mirror.extend_route_observe_window,
        qqma_session_mirror.complete_route_runs,
        qqma_session_mirror.claim_route_delivery_signature,
        qqma_session_mirror.release_route_delivery_signature,
    ) = old['mirror_hooks']


def main() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old = _patch_state(root)
        try:
            asset_service.initialize_store()
            user_id = 'u-cat-mirror'
            asset_service.apply_item_changes(
                user_id,
                adds={'cat_feed:dried_fish': 1},
                source='unit_seed',
                label_fn=cat_feeding.cat_feed_item_label,
                category_fn=cat_feeding.cat_feed_item_category,
            )
            before = ups.load_user_profile(user_id)
            assert before['affinity']['affinity_score'] == 50
            assert cat_feeding.injection_context(user_id)['total_count'] == 1

            raw = {
                'user_id': user_id,
                'reply': '吃掉了喵',
                'safety': 'ok',
                'reason': '',
                'affinity': {
                    'event_type': 'relationship_positive',
                    'delta_affinity': 1,
                    'delta_trust': 1,
                    'scene_id': 'cat_feed_dried_fish',
                    'branch_flag': 'cat_feed_accepted',
                    'chapter_progress': 99,
                    'chapter_progress_delta': 5,
                    'confidence': 0.91,
                    'reason_tag': 'gift_feed',
                    'reason': '确实消耗小鱼干并接受投喂',
                },
                'impression': {
                    'profile_ops': [{
                        'op': 'add',
                        'category': 'relationship_fact',
                        'text': '曾认真投喂Alyx小鱼干',
                        'aliases': [],
                        'confidence': 0.86,
                    }],
                    'confidence': 0.86,
                    'reason': '用户完成一次有效投喂',
                },
                'item_changes': [{'item_id': 'cat_feed:dried_fish', 'delta': -1, 'reason': 'feeding_accepted'}],
            }
            output_text = json.dumps(raw, ensure_ascii=False)

            sent: list[tuple[str, str]] = []
            qqma_session_mirror._post_json = lambda *_args, **_kwargs: {
                'outputs': [{
                    'id': 'out-cat-1',
                    'run_id': 'run-cat-1',
                    'timestamp_ms': 100,
                    'output_type': 'assistant',
                    'text': output_text,
                }]
            }
            qqma_session_mirror.send_private_reply = lambda uid, text, **_kwargs: sent.append((uid, text)) or {'success': True}
            qqma_session_mirror.update_route_cursor = lambda *_args, **_kwargs: None
            qqma_session_mirror.extend_route_observe_window = lambda *_args, **_kwargs: None
            qqma_session_mirror.complete_route_runs = lambda *_args, **_kwargs: None
            qqma_session_mirror.claim_route_delivery_signature = lambda *_args, **_kwargs: True
            qqma_session_mirror.release_route_delivery_signature = lambda *_args, **_kwargs: None

            delivered = qqma_session_mirror._scan_route({
                'route_key': 'private:u-cat-mirror',
                'session_id': 'agent:qqmanageragent:test',
                'scene': 'private',
                'user_id': user_id,
                'active_run_ids': ['run-cat-1'],
                'last_submit_ms': 0,
                'last_seen_timestamp_ms': 0,
                'last_seen_output_ids': [],
            }, worker_url='http://127.0.0.1:18916')

            assert delivered == 1
            assert sent == [(user_id, '吃掉了喵')]
            assert cat_feeding.injection_context(user_id)['total_count'] == 0
            profile = ups.load_user_profile(user_id)
            affinity = profile['affinity']
            assert affinity['affinity_score'] == 51
            assert affinity['trust_score'] == 51
            assert affinity['chapter_progress'] == 5
            assert affinity['history'][-1]['chapter_progress_delta'] == 5
            saved = json.loads((ups.PROFILE_ROOT / f'{user_id}.json').read_text(encoding='utf-8'))
            assert saved['runtime_profile']['affinity']['affinity_score'] == 51
        finally:
            _restore_state(old)
    print('OK: QQMA cat-feeding mirror state updates verified')


if __name__ == '__main__':
    main()
