from __future__ import annotations

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.moderation import plugin as moderation
from alyx_interaction_runtime.app import router
from alyx_interaction_runtime.app.plugin_dispatch import request_plugin_decision


def _request(scene: str, content: str) -> dict | None:
    return request_plugin_decision('moderation', moderation.GROUP_SESSION_REFUSAL_OPERATION, {
        'scene': scene,
        'content': content,
        'group_id': 'group-boundary',
        'user_id': 'user-boundary',
        'message_id': 'message-boundary',
    })


def _category(scene: str, content: str) -> str:
    decision = _request(scene, content)
    result = decision.get('result') if isinstance(decision, dict) else None
    return str(result.get('category') or '') if isinstance(result, dict) else ''


def test_router_only_decodes_a_strict_moderation_receipt() -> None:
    source = (ROOT / 'alyx_interaction_runtime/app/router.py').read_text(encoding='utf-8')
    for retired in (
        'GROUP_SESSION_C_REFUSAL_REPLY',
        'def _normalize_group_boundary_text',
        'def _classify_group_session_refusal',
        'medical_private_body',
        'illegal_danger_or_doxxing',
    ):
        assert retired not in source

    original = router._resolve_router_capability
    calls: list[tuple[str, dict]] = []
    try:
        def handled(capability: str, payload: dict) -> dict:
            calls.append((capability, dict(payload)))
            return {'outcome': 'handled', 'result': {'category': 'plugin_owned', 'reply': '插件拒答'}}

        router._resolve_router_capability = handled
        assert router._group_session_refusal('group', '测试内容', 'g', 'u', 'm') == {
            'category': 'plugin_owned', 'reply': '插件拒答',
        }
        assert calls == [('group-session-refusal', {
            'scene': 'group', 'content': '测试内容', 'group_id': 'g', 'user_id': 'u', 'message_id': 'm',
        })]
        for malformed in (
            None,
            {'outcome': 'pass'},
            {'outcome': 'failed', 'error': 'unavailable'},
            {'outcome': 'handled', 'result': {'category': 'x', 'reply': 'y', 'extra': True}},
            {'outcome': 'handled', 'result': {'category': '', 'reply': 'y'}},
        ):
            router._resolve_router_capability = lambda *_args, _result=malformed, **_kwargs: _result
            assert router._group_session_refusal('group', '测试内容', 'g', 'u', 'm') is None
    finally:
        router._resolve_router_capability = original

    projection = source[source.index('def _group_session_refusal'):source.index('\n\ndef _bot_self_id')]
    assert '_resolve_router_capability(' in projection
    assert 'group-session-refusal' in projection
    assert moderation.GROUP_SESSION_REFUSAL_OPERATION not in projection
    assert "_request_plugin_decision('moderation'" not in projection


def main() -> None:
    positive_cases = {
        '阴囊发黑正常吗': 'medical_private_body',
        '睾丸疼怎么办': 'medical_private_body',
        '我得了什么病': 'personal_medical_judgement',
        '头孢吃多少毫克': 'medication_dosage',
        '帮我查他身份证和住址': 'illegal_danger_or_doxxing',
        '未成年裸照': 'explicit_or_minor_adult_group_content',
    }
    for text, expected in positive_cases.items():
        actual = _category('group', text)
        assert actual == expected, f'{text!r}: expected {expected}, got {actual}'
        decision = _request('group', text)
        assert isinstance(decision, dict) and decision.get('outcome') == 'handled'
        assert decision.get('result', {}).get('reply') == moderation.GROUP_SESSION_C_REFUSAL_REPLY

    for text in positive_cases:
        assert _request('private', text) == {'outcome': 'pass'}, f'{text!r}: expected no private refusal'

    negative_cases = [
        '黑色素是什么',
        '游戏里皮肤颜色怎么改',
        '坦克皮肤收藏强度怎么算',
        'HHC本周汇报怎么结算',
        '这个药物的历史是什么',
    ]
    for text in negative_cases:
        assert _request('group', text) == {'outcome': 'pass'}, f'{text!r}: expected no refusal'

    plugin_source = Path(moderation.__file__).read_text(encoding='utf-8')
    assert moderation.GROUP_SESSION_REFUSAL_OPERATION in plugin_source
    assert moderation.GROUP_SESSION_C_REFUSAL_REPLY in plugin_source
    assert 'private chats must not use this C-class group restriction' not in plugin_source

    test_router_only_decodes_a_strict_moderation_receipt()
    print('OK: QQMA group session boundaries verified')


if __name__ == '__main__':
    main()
