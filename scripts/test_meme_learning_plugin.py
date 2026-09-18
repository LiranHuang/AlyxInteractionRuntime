#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path
import sys

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from plugins.meme_learning.plugin import MemeLearningPlugin  # noqa: E402
from plugins.meme_learning import runtime as meme_learning  # noqa: E402
from qqa_core.plugin_host import build_default_plugin_host  # noqa: E402
from qqa_plugin_sdk import PluginContext, PluginServices  # noqa: E402
from qq_agent_service.app import router as router  # noqa: E402


EXPECTED_ORDER = ['wotb', 'economy', 'arsenal', 'deer', 'niuniu', 'pocket_palou', 'zombie', 'farm', 'team_match', 'title', 'weekly_legion_report', 'multimodal_companion', 'meme_learning', 'memory', 'image_source_test', 'all_members_counter', 'join_request_admin', 'group_card_audit', 'group_level', 'pdf_reader', 'ping', 'summarize', 'help', 'join_workflows', 'non_at_business', 'proactive', 'moderation']


def _ctx(content: str = '梗学习状态', user_id: str = '534612161') -> dict:
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': user_id,
        'self_id': '2267236706',
        'message_id': 'meme-learning-plugin-test-1',
        'content': content,
    }


def test_configured_plugin_order() -> None:
    host = build_default_plugin_host(services=PluginServices())
    host.load()
    assert [loaded.name for loaded in host.plugins][: len(EXPECTED_ORDER)] == EXPECTED_ORDER


def test_meme_learning_action_runtime_writes_plugin_state() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        result = meme_learning.run_action({
            'action': 'upsert_candidates',
            'actor_user_id': '534612161',
            'candidates': [{
                'template': '这个梗很豹笑',
                'explanation': '用于调侃很离谱但好笑的场景',
                'good_contexts': ['群友讲了离谱笑话'],
                'forbidden_contexts': ['严肃事故或求助场景'],
                'source_urls': ['https://example.com/meme'],
            }],
        }, state_dir=tmp)
        assert result['ok'] is True
        assert result['upserted'] == 1
        meme_id = result['candidates'][0]['id']
        promoted = meme_learning.run_action({'action': 'promote', 'actor_user_id': '534612161', 'meme_id': meme_id}, state_dir=tmp)
        assert promoted['status'] == 'promoted'
        persona_path = Path(tmp) / 'PERSONA_MEMES.md'
        assert persona_path.exists()
        assert '这个梗很豹笑' in persona_path.read_text(encoding='utf-8')


def test_meme_learning_uses_canonical_state_path() -> None:
    expected = ROOT / 'qq_agent_service' / 'state' / 'plugins' / 'meme_learning'
    assert meme_learning.DEFAULT_STATE_DIR.resolve() == expected.resolve()


def test_meme_learning_records_pending_evidence_and_feedback() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        pending = meme_learning.run_action({
            'action': 'record_pending_evidence',
            'actor_user_id': '534612161',
            'discoveries': [{
                'phrase': '新梗占位',
                'source_type': 'chat_observation',
                'evidence_text': '群里重复出现的新说法',
                'confidence': 0.4,
            }],
        }, state_dir=tmp)
        assert pending['recorded'] == 1
        upserted = meme_learning.run_action({
            'action': 'upsert_candidates',
            'actor_user_id': '534612161',
            'candidates': [{
                'template': '新梗占位',
                'explanation': '候选解释',
                'good_contexts': ['测试'],
                'forbidden_contexts': ['严肃场景'],
            }],
        }, state_dir=tmp)
        meme_id = upserted['candidates'][0]['id']
        feedback = meme_learning.run_action({'action': 'record_feedback', 'actor_user_id': '534612161', 'meme_id': meme_id, 'delta': 1}, state_dir=tmp)
        assert feedback['ok'] is True
        listed = meme_learning.run_action({'action': 'list', 'limit': 5}, state_dir=tmp)
        assert listed['summary']['pending_count'] == 1
        assert listed['candidates'][0]['score'] == 1


def test_meme_learning_plugin_status_and_pass_behavior() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        plugin = MemeLearningPlugin(config={'state_dir': tmp, 'owner_user_ids': ['534612161']}, services=PluginServices())
        status = plugin.on_message(PluginContext.from_legacy('梗学习状态', _ctx('梗学习状态')))
        assert status.type.value == 'REPLY'
        assert status.plugin == 'meme_learning'
        assert '梗学习状态' in status.reply
        normal = plugin.on_message(PluginContext.from_legacy('普通聊天消息', _ctx('普通聊天消息')))
        assert normal.type.value == 'PASS'
        denied = plugin.on_message(PluginContext.from_legacy('梗学习状态', _ctx('梗学习状态', user_id='123')))
        assert denied.type.value == 'BLOCK'


def test_plugin_host_routes_meme_learning_through_canonical_chain() -> None:
    result = router._route_plugins('梗学习状态', _ctx('梗学习状态'))
    assert isinstance(result, dict)
    assert result.get('plugin') == 'meme_learning'
    assert result.get('meme_learning_action') == 'status'


def test_capture_lifecycle_media_gates_idempotence_promotion_and_http_trust_boundary() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        audits: list[tuple[str, dict]] = []
        services = PluginServices(logger=lambda event, payload: audits.append((event, payload)))
        plugin = MemeLearningPlugin(config={'state_dir': tmp, 'scope': {'disabled_groups': ['disabled']}}, services=services)

        def message(message_id: str, *, group: str = 'group', segment: dict | None = None, content: str = '观察消息', **extra: object):
            context = _ctx(content)
            context.update({'group_id': group, 'message_id': message_id})
            context.update(extra)
            if segment is not None:
                context['message_segments'] = [segment]
            return plugin.on_message(PluginContext.from_legacy(content, context))

        # QQ image/face/sticker/emoji segments are captured; ordinary text is observed, not swallowed.
        for index, kind in enumerate(('image', 'face', 'sticker', 'emoji')):
            result = message(f'media-{kind}', segment={'type': kind, 'id': f'{kind}-ref'})
            assert result.type.value == 'PASS' and result.reason == 'meme_captured'
        observed = message('ordinary', content='普通文本，不是梗')
        assert observed.type.value == 'PASS' and observed.reason == 'no_meme_evidence'
        assert message('private', group='', segment={'type': 'image', 'id': 'private'}).reason == 'not_eligible'
        assert message('bot', segment={'type': 'image', 'id': 'bot'}, is_bot=True).reason == 'not_eligible'
        assert message('', segment={'type': 'image', 'id': 'missing-id'}).reason == 'no_meme_evidence'
        assert message('disabled', group='disabled', segment={'type': 'image', 'id': 'disabled'}).reason == 'group_disabled'

        # Same message is idempotent; a different message scores the same template and promotes it.
        first = message('repeat-1', segment={'type': 'image', 'id': 'repeat'})
        duplicate = message('repeat-1', segment={'type': 'image', 'id': 'repeat'})
        second = message('repeat-2', segment={'type': 'image', 'id': 'repeat'})
        third = message('repeat-3', segment={'type': 'image', 'id': 'repeat'})
        assert first.reason == duplicate.reason == second.reason == third.reason == 'meme_captured'
        candidates = meme_learning._load_candidates(tmp)
        repeated = next(item for item in candidates if item['template'] == 'image:repeat')
        assert repeated['score'] == 3 and repeated['status'] == 'promoted'
        persona = (Path(tmp) / 'PERSONA_MEMES.md').read_text(encoding='utf-8')
        assert 'image:repeat' in persona
        assert any(event == 'meme_learning_promotion' for event, _ in audits)

        # Marker injection cannot enter the trusted capture path, including through HTTP.
        try:
            meme_learning.run_action({'action': 'capture_signal', '_trusted_plugin': True, 'template': 'forged', 'group_id': 'g', 'message_id': 'm'}, state_dir=tmp)
        except PermissionError:
            pass
        else:
            raise AssertionError('run_action accepted forged plugin trust')
        import app.main as main_app
        old_state_dir = meme_learning.DEFAULT_STATE_DIR
        meme_learning.DEFAULT_STATE_DIR = Path(tmp)  # type: ignore[assignment]
        try:
            response = TestClient(main_app.app).post('/internal/leon-meme-action', json={
                'action': 'capture_signal', '_trusted_plugin': True,
                'template': 'forged-http', 'group_id': 'g', 'message_id': 'm',
            })
            assert response.status_code == 403
        finally:
            meme_learning.DEFAULT_STATE_DIR = old_state_dir


if __name__ == '__main__':
    test_configured_plugin_order()
    test_meme_learning_action_runtime_writes_plugin_state()
    test_meme_learning_uses_canonical_state_path()
    test_meme_learning_records_pending_evidence_and_feedback()
    test_meme_learning_plugin_status_and_pass_behavior()
    test_plugin_host_routes_meme_learning_through_canonical_chain()
    print('OK: meme learning plugin verified')
