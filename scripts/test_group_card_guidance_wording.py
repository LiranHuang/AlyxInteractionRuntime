from qq_agent_service.skills import join_welcome, wotb_stats
from qq_agent_service.app.openclaw_persistent_backend import _extra_system_prompt_for_payload

NEW_GUIDE = 'x团+【个性名】+游戏昵称'
OLD_GUIDES = [
    'M团 动员兵 LeonYellow',
    'M团 LeonYellow',
    'V团 动员兵 CN_BlackOrWhite',
    '分团 + 游戏ID',
    '分团/职务 + 游戏ID',
]


def _assert_new_without_old(text: str) -> None:
    assert NEW_GUIDE in text, text
    for old in OLD_GUIDES:
        assert old not in text, text


def test_join_welcome_guidance_uses_new_card_format():
    text = join_welcome._build_message('10001', None, None)
    _assert_new_without_old(text)


def test_wotb_card_gate_guidance_uses_new_card_format():
    old_candidates = wotb_stats.extract_game_id_candidates_from_card
    old_prefix = wotb_stats.parse_card_prefix
    old_find = wotb_stats._find_binding_for_user
    old_search = wotb_stats._search_candidates
    try:
        wotb_stats.extract_game_id_candidates_from_card = lambda card: []
        ret = wotb_stats.chat_gate_wotb_identity_check({'group_id': 'g1', 'user_id': 'u1', 'sender_card': ''}, 'hi')
        _assert_new_without_old(ret['reply'])
        wotb_stats.extract_game_id_candidates_from_card = lambda card: ['GameNick']
        wotb_stats.parse_card_prefix = lambda card: {'prefix_valid': False, 'division': '', 'role_prefix': ''}
        wotb_stats._find_binding_for_user = lambda *a, **k: {'nickname': 'BoundNick'}
        ret = wotb_stats.chat_gate_wotb_identity_check({'group_id': 'g1', 'user_id': 'u1', 'sender_card': 'GameNick'}, 'hi')
        _assert_new_without_old(ret['reply'])
    finally:
        wotb_stats.extract_game_id_candidates_from_card = old_candidates
        wotb_stats.parse_card_prefix = old_prefix
        wotb_stats._find_binding_for_user = old_find
        wotb_stats._search_candidates = old_search


def test_wotb_card_gate_prefix_invalid_auto_bind_and_fix_card():
    old_candidates = wotb_stats.extract_game_id_candidates_from_card
    old_prefix = wotb_stats.parse_card_prefix
    old_find = wotb_stats._find_binding_for_user
    old_search = wotb_stats._search_candidates
    old_finalize = wotb_stats.wotb_binding._finalize_bind_candidate
    try:
        wotb_stats.extract_game_id_candidates_from_card = lambda card: ['yhf2468']
        wotb_stats.parse_card_prefix = lambda card: {'prefix_valid': False, 'division': '', 'role_prefix': ''}
        wotb_stats._find_binding_for_user = lambda *a, **k: {}
        wotb_stats._search_candidates = lambda *a, **k: [{'nickname': 'yhf2468', 'canonical_nickname': 'yhf2468', 'region': 'asia', 'account_id': 123, 'clan': {'tag': 'HHC-F'}}]
        wotb_stats.wotb_binding._finalize_bind_candidate = lambda context, user_id, chosen: '检测到群名片不符合绑定账号，已自动修改为：F团 yhf2468'
        ret = wotb_stats.chat_gate_wotb_identity_check({'group_id': 'g1', 'user_id': 'u1', 'sender_card': 'yhf2468'}, 'hi')
        assert ret.get('decision') == 'auto_bind', ret
        assert '已自动修改为' in str(ret.get('reply') or ''), ret
    finally:
        wotb_stats.extract_game_id_candidates_from_card = old_candidates
        wotb_stats.parse_card_prefix = old_prefix
        wotb_stats._find_binding_for_user = old_find
        wotb_stats._search_candidates = old_search
        wotb_stats.wotb_binding._finalize_bind_candidate = old_finalize


def test_qqma_newcomer_prompt_uses_new_card_format():
    prompt = _extra_system_prompt_for_payload({'task_type': 'newcomer_joined'})
    _assert_new_without_old(prompt)


if __name__ == '__main__':
    test_join_welcome_guidance_uses_new_card_format()
    test_wotb_card_gate_guidance_uses_new_card_format()
    test_wotb_card_gate_prefix_invalid_auto_bind_and_fix_card()
    test_qqma_newcomer_prompt_uses_new_card_format()
    print('OK: group card guidance wording verified')
