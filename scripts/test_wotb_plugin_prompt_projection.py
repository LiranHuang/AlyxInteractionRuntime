#!/usr/bin/env python3
from __future__ import annotations

import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alyx_plugin_sdk import PluginContext, PluginResultType
from plugins.wotb.plugin import WOTB_QQMA_PROMPT_FRAGMENTS_OPERATION, WotbPlugin


def _prompt_context(payload: dict) -> PluginContext:
    return PluginContext.from_legacy('', {
        '_alyx_internal_operation': WOTB_QQMA_PROMPT_FRAGMENTS_OPERATION,
        '_alyx_internal_payload': payload,
    })


def test_wotb_plugin_owns_binding_prompt_fragment() -> None:
    plugin = WotbPlugin()
    plugin.service.binding_for_user = lambda user_id: {
        'nickname': 'Tester', 'region': 'asia', 'clan_tag': 'AIR',
    } if user_id == 'u-1' else None

    bound = plugin.on_message(_prompt_context({'user_id': 'u-1', 'task_type': 'chat'}))
    assert bound.type == PluginResultType.REPLY
    assert bound.payload['decision'] == {
        'outcome': 'available',
        'fragments': [{
            'slot': 'wotb_binding', 'priority': 58,
            'lines': ['【WoTB绑定】', '昵称=Tester；服务器=ASIA；军团=AIR'],
        }],
    }

    unbound = plugin.on_message(_prompt_context({'user_id': 'u-2', 'task_type': 'chat'}))
    assert unbound.payload['decision']['fragments'][0]['lines'] == ['【WoTB绑定】', '状态=未绑定']
    assert plugin.on_message(_prompt_context({'user_id': 'u-1', 'task_type': 'group_proactive_topic'})).payload['decision'] == {
        'outcome': 'available', 'fragments': [],
    }


def test_air_core_has_no_wotb_speaker_projection() -> None:
    router = (ROOT / 'alyx_interaction_runtime/app/router.py').read_text(encoding='utf-8')
    backend = (ROOT / 'alyx_interaction_runtime/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    manifest = yaml.safe_load((ROOT / 'alyx_interaction_runtime/config/plugins.yaml').read_text(encoding='utf-8'))
    wotb = next(item for item in manifest['plugins'] if item['name'] == 'wotb')
    assert wotb['qqma_prompt_injection'] == {'operation': WOTB_QQMA_PROMPT_FRAGMENTS_OPERATION}
    assert '_find_wotb_binding_for_user' not in router
    assert "'wotb_binding'" not in router
    assert "has_wotb_binding" not in router
    assert "speaker.get('wotb_binding')" not in backend
    assert 'wotb={bind_text}' not in backend


if __name__ == '__main__':
    test_wotb_plugin_owns_binding_prompt_fragment()
    test_air_core_has_no_wotb_speaker_projection()
    print('OK: WoTB binding prompt projection is plugin-owned')
