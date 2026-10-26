#!/usr/bin/env python3
from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginServices  # noqa: E402
from plugins.non_at_business import runtime as non_at_group_commands  # noqa: E402


EXPECTED_ORDER = [
    'wotb',
    'economy',
    'arsenal',
    'deer',
    'niuniu',
    'pocket_palou',
    'zombie',
    'farm',
    'team_match',
    'title',
    'comfyui_wai',
    'acestep_singing',
    'cosyvoice_tts',
    'weekly_legion_report',
    'multimodal_companion',
    'meme_learning',
    'memory',
    'image_source_test',
    'all_members_counter',
    'join_request_admin',
    'group_card_audit',
    'pdf_reader',
    'ping',
    'summarize',
    'help',
    'join_workflows',
    'non_at_business',
    'proactive',
    'alyx_daily_welfare',
    'persona_progression',
    'moderation',
    'startup_wake_notice',
]


def _ctx(content: str = '设置头衔') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'self_id': '2267236706',
        'message_id': 'group-games-retirement-test-1',
        'content': content,
    }


def test_group_games_plugin_removed_from_configured_chain() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    loaded_names = [loaded.name for loaded in host.plugins]
    assert loaded_names[: len(EXPECTED_ORDER)] == EXPECTED_ORDER
    assert 'group_games' not in loaded_names


def test_group_games_plugin_directory_removed() -> None:
    assert not (ROOT / 'plugins' / 'group_games').exists()


def test_non_at_title_no_longer_uses_group_games_boundary() -> None:
    result = non_at_group_commands.route('设置头衔 测试', _ctx('设置头衔 测试'))
    assert result is None or result.get('non_at_handler') != 'group_games'
    assert result is None or result.get('source') != 'group_games_non_at'


if __name__ == '__main__':
    test_group_games_plugin_removed_from_configured_chain()
    test_group_games_plugin_directory_removed()
    test_non_at_title_no_longer_uses_group_games_boundary()
    print('OK: group games compatibility plugin retired')
