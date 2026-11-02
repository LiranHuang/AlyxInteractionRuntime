#!/usr/bin/env python3
from __future__ import annotations

import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'alyx_interaction_runtime'))

_TEST_ENV = tempfile.TemporaryDirectory(prefix='wotb-compare-air-mcp-')
_RUNTIME_ROOT = Path(_TEST_ENV.name)
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text(
    'safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n',
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text(
    (ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml').read_text(encoding='utf-8'),
    encoding='utf-8',
)
(_RUNTIME_ROOT / 'openclaw.json').write_text('{}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'openclaw').write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_RUNTIME_ROOT / 'openclaw.json'),
    'OPENCLAW_BIN': str(_RUNTIME_ROOT / 'openclaw'),
})

from plugins.wotb import runtime as wotb_stats  # noqa: E402
from plugins.wotb.plugin import WOTB_COMPARE_OUTPUT_OPERATION, WotbPlugin  # noqa: E402
from alyx_plugin_sdk import PluginContext  # noqa: E402


def _bundle(account_id: int, nickname: str, battles: int, tank_name: str) -> dict:
    return {
        'profile': {
            '_id': account_id,
            'nickname': nickname,
            'region': 'asia',
            'statistics': {
                'all': {'battles': battles, 'wins': int(battles * 0.6), 'damage_dealt': battles * 2000},
                'special': {'winrate': 60.0, 'dpb': 2000},
                'wn8': 2500,
            },
            'last_battle_time': 1780070000,
        },
        'recent_activity': {'activity_status': '7 天内活跃'},
        'clan_info': {'clan_tag': 'HHC', 'clan_name': 'HHC_中国铁血军团'},
        'period_stats': {
            '30d': {'battles': 12, 'winrate': 66.7, 'avg_damage': 2300, 'wn8': 2800},
            '60d': {'battles': 20, 'winrate': 65.0, 'avg_damage': 2250, 'wn8': 2700},
            '90d': {'battles': 30, 'winrate': 64.0, 'avg_damage': 2200, 'wn8': 2600},
        },
        'top_tanks': [
            {'tank_name': tank_name, 'tier': 10, 'battles': 100, 'winrate': 62.0, 'average_damage': 2600, 'wn8': 3000},
        ],
    }


def test_wotb_compare_queues_air_mcp_with_detailed_base_reply() -> None:
    original_search = wotb_stats._search_candidates  # noqa: SLF001
    original_api_build = wotb_stats._api_build_profile  # noqa: SLF001
    original_basic_build = wotb_stats._build_profile_bundle  # noqa: SLF001
    original_submitter = wotb_stats._MODEL_TASK_SUBMITTER  # noqa: SLF001
    original_pass = wotb_stats._with_wotb_stats_daily_pass  # noqa: SLF001
    calls: list[tuple[str, int, int]] = []
    submitted: list[dict] = []

    try:
        wotb_stats._search_candidates = lambda nickname, server=None: [{  # noqa: SLF001
            'nickname': nickname,
            'region': server or 'asia',
            'account_id': 101 if nickname == 'AlphaUser' else 202,
        }]

        def fake_api_build(server, account_id, top_tank_limit=0):
            calls.append((server, int(account_id), top_tank_limit))
            assert top_tank_limit == 5
            if int(account_id) == 101:
                return _bundle(101, 'AlphaUser', 1000, 'T-62A')
            return _bundle(202, 'BravoUser', 2000, 'Grille 15')

        wotb_stats._api_build_profile = fake_api_build  # noqa: SLF001
        wotb_stats._build_profile_bundle = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('basic bundle must not be used'))  # noqa: SLF001
        wotb_stats.configure_model_task_submitter(
            lambda payload, **kwargs: submitted.append({'payload': payload, **kwargs}) or {
                'task_id': 'air-wotb-compare-1',
                'session_id': 'g:1072756612:u:534612161',
            }
        )
        wotb_stats._with_wotb_stats_daily_pass = lambda _context, fn, feature='': fn()  # noqa: SLF001

        result = wotb_stats._handle_compare(  # noqa: SLF001
            {'group_id': '1072756612', 'user_id': '534612161', 'message_id': 'compare-message-1'},
            '对比战绩 AlphaUser 和 BravoUser',
        )
        assert isinstance(result, dict)
        assert result == {'handled': True, 'reply': ''}
        assert calls == [('asia', 101, 5), ('asia', 202, 5)]
        assert len(submitted) == 1
        assert submitted[0]['scene'] == 'group'
        assert submitted[0]['user_id'] == '534612161'
        assert submitted[0]['group_id'] == '1072756612'
        assert submitted[0]['message_id'] == 'compare-message-1'
        payload = submitted[0]['payload']
        base_reply = payload['plugin_completion']['base_reply']
        assert payload['plugin_completion']['operation'] == wotb_stats.WOTB_COMPARE_COMPLETION_OPERATION
        assert '30 DAYS CHANGE：12 BATTLES' in base_reply
        assert 'TOP TANKS：T-62A vs Grille 15' in base_reply
        assert '30 DAYS CHANGE：暂无 vs 暂无' not in base_reply
        assert 'TOP TANKS：暂无 vs 暂无' not in base_reply
        source = Path(wotb_stats.__file__).read_text(encoding='utf-8')
        assert 'generate_model_reply' not in source
        assert 'alyx_interaction_runtime.app.model_backend' not in source
    finally:
        wotb_stats._search_candidates = original_search  # noqa: SLF001
        wotb_stats._api_build_profile = original_api_build  # noqa: SLF001
        wotb_stats._build_profile_bundle = original_basic_build  # noqa: SLF001
        wotb_stats.configure_model_task_submitter(original_submitter)
        wotb_stats._with_wotb_stats_daily_pass = original_pass  # noqa: SLF001


def test_wotb_compare_output_plugin_composes_final_air_reply() -> None:
    base_reply = '基础对比\n30 DAYS CHANGE：12 BATTLES vs 20 BATTLES'
    state = {'reply': 'Alpha 更强。', 'metadata': {}, 'audit_events': [], 'media': [], 'delivery_effects': []}
    result = WotbPlugin().on_message(PluginContext.from_legacy('', {
        '_alyx_internal_operation': WOTB_COMPARE_OUTPUT_OPERATION,
        '_alyx_internal_payload': {
            'state': state,
            'context': {
                'task_type': 'wotb_compare',
                'raw_output_text': 'Alpha 更强，Bravo 更活跃。',
                'turn_context': {'plugin_completion': {
                    'operation': wotb_stats.WOTB_COMPARE_COMPLETION_OPERATION,
                    'base_reply': base_reply,
                }},
            },
        },
    })).payload['decision']['state']

    assert result['reply'] == f'{base_reply}\n\nAlyx 评价：\nAlpha 更强，Bravo 更活跃。'
    assert result['metadata']['air_output_disposition'] == 'handled'
    assert result['audit_events'][-1]['event_type'] == 'wotb_compare_output_completed'


def main() -> None:
    test_wotb_compare_queues_air_mcp_with_detailed_base_reply()
    test_wotb_compare_output_plugin_composes_final_air_reply()
    print('ok')


if __name__ == '__main__':
    main()
