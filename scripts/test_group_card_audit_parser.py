from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from qq_agent_service.skills.group_card_audit import parse_group_card


def test_game_id_before_chinese_suffix_note_with_binding():
    parsed = parse_group_card('M团 youvery6老六', expected_game_id='youvery6')
    assert parsed['valid'] is True, parsed
    assert parsed['division'] == 'M团', parsed
    assert parsed['game_id'] == 'youvery6', parsed
    assert parsed['suffix_note'] == '老六', parsed
    assert parsed['modifier'] == '', parsed


def test_game_id_before_multi_token_suffix_note_without_binding():
    parsed = parse_group_card('A团 Xiao_xing_you最菜的家伙 垃圾，')
    assert parsed['valid'] is True, parsed
    assert parsed['game_id'] == 'Xiao_xing_you', parsed
    assert parsed['suffix_note'] == '最菜的家伙 垃圾，', parsed
    assert parsed['modifier'] == '', parsed


def test_role_prefix_with_attached_suffix_note_and_binding():
    parsed = parse_group_card('K团副 lc19970117半退游口模党', expected_game_id='lc19970117')
    assert parsed['valid'] is True, parsed
    assert parsed['division'] == 'K团', parsed
    assert parsed['role_prefix'] == '团副', parsed
    assert parsed['game_id'] == 'lc19970117', parsed
    assert parsed['suffix_note'] == '半退游口模党', parsed


def test_modifier_before_game_id_still_uses_tail_game_id():
    parsed = parse_group_card('V团 世界第一天才 sudakamisama')
    assert parsed['valid'] is True, parsed
    assert parsed['modifier'] == '世界第一天才', parsed
    assert parsed['game_id'] == 'sudakamisama', parsed
    assert parsed['suffix_note'] == '', parsed


def test_missing_game_id_does_not_accept_chinese_suffix_as_id():
    parsed = parse_group_card('M团 老六')
    assert parsed['valid'] is False, parsed
    assert parsed['game_id'] == '', parsed
    assert parsed['reason'] == '缺少游戏ID', parsed


if __name__ == '__main__':
    test_game_id_before_chinese_suffix_note_with_binding()
    test_game_id_before_multi_token_suffix_note_without_binding()
    test_role_prefix_with_attached_suffix_note_and_binding()
    test_modifier_before_game_id_still_uses_tail_game_id()
    test_missing_game_id_does_not_accept_chinese_suffix_as_id()
    print('OK: group card audit parser verified')
