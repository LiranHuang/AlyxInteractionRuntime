from __future__ import annotations

import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from qq_agent_service.app.qqma_memory_v2 import user_recent_context as recent_context
from qq_agent_service.app.qqma_memory_v2 import group_recent_context
from qq_agent_service.app.qqma_memory_v2.build_l1_packet import build_l1_packet, render_l1_packet
from qq_agent_service.app.qqma_memory_v2.assemble_qqma_memory_prompt import build_memory_recall_query
from qq_agent_service.app import router
from app.adapters.snowluma_inbound import normalize_snowluma_event
from plugins.memory.plugin import MemoryPlugin, ROUTER_INSTRUCTION_INTERACTION_OPERATION
import plugins.memory.plugin as memory_plugin_module
from qqa_plugin_sdk import PluginContext


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        recent_context.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]
        group_recent_context.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]

        recent_context.record_user_recent_context(
            '534612161',
            group_id='999999',
            scene='private',
            role='user',
            text='私聊不应该携带群号',
            message_id='private-internal-1',
        )
        recent_context.record_user_recent_context(
            '534612161',
            group_id='1072756612',
            scene='group',
            role='user',
            text='测试 message id 写入',
            message_id='qqa-in-2072926756',
            display_name='Leon Display',
            sender_card='LeonCard',
            nickname='LeonNick',
        )
        recent_context.record_user_recent_context(
            '534612161',
            group_id='1072756612',
            scene='group',
            role='user',
            text='raw Snowluma 数字 id 应该进入 user recent',
            message_id='2072926756',
        )
        recent_context.record_user_recent_context(
            '534612161',
            group_id='1072756612',
            scene='group',
            role='user',
            text='旧 snowluma-in uuid 应该从 prompt id 移除',
            message_id='snowluma-in-old-uuid',
        )
        recent_context.record_user_recent_context(
            '534612161',
            group_id='1072756612',
            scene='group',
            role='assistant',
            text='没有发送回执 id 的本地记录',
        )
        recent_context.record_user_recent_context(
            '534612161',
            group_id='1072756612',
            scene='group',
            role='user',
            text='历史里提到了【稳定记忆】和【长期记忆】这些 prompt 标签',
            message_id='1999888777',
        )

        ctx = recent_context.get_user_recent_context('534612161', limit=8)
        entries = ctx.get('entries') or []
        assert entries[0].get('scope') == 'private', 'private user recent context should record private scope'
        assert entries[0].get('group_id') == '', 'private user recent context must not carry a concrete group_id'
        assert 'message_id' not in entries[0], 'non-numeric internal ids must not be recorded in user recent context'
        assert entries[1].get('message_id') == '2072926756', 'prefixed numeric ids should normalize to the short QQ message id'
        assert entries[1].get('user_id') == '534612161'
        assert entries[1].get('user_name') == 'Leon Display', 'user_name should preserve the explicit display-name precedence'
        assert entries[1].get('nickname') == 'LeonNick'
        assert entries[1].get('display_name') == 'Leon Display'
        assert entries[1].get('sender_card') == 'LeonCard'
        assert entries[1].get('aliases') == ['Leon Display', 'LeonNick', 'LeonCard']
        assert entries[2].get('message_id') == '2072926756', 'raw numeric QQ message_id must be recorded in user recent context'
        assert 'message_id' not in entries[3], 'uuid-style internal ids must not be exposed in user recent context'
        assert 'message_id' not in entries[4], 'missing ids should not be fabricated for assistant turns'

        group_recent_context.record_group_recent_context(
            '1072756612',
            '998877',
            role='assistant',
            text='近期群聊记录不应该逐条携带群号',
            message_id='3098765432',
        )
        group_recent_context.record_group_recent_context(
            '1072756612',
            '534612161',
            role='user',
            text='@Alyx 任务A先别收口，等我补材料',
            message_id='1631356133',
            sender_card='LeonCard',
            nickname='LeonNick',
        )
        group_recent_context.record_group_recent_context(
            '1072756612',
            '2267236706',
            role='assistant',
            text='我先记着任务A还没收口，后面继续跟。',
            message_id='1631356134',
        )
        group_recent_context.record_group_recent_context(
            '1072756612',
            '1677023143',
            role='user',
            text='@Alyx 任务A处理完记得回来汇报进展。',
            message_id='901982512',
        )
        group_recent_context.record_group_recent_context(
            '1072756612',
            '1677023143',
            role='user',
            text='@Alyx 任务A的事呢？别光开新分支。',
            message_id='896368229',
        )

        packet = build_l1_packet(user_id='534612161', group_id='1072756612', current_text='@Alyx 任务A的事呢？别光开新分支')
        rendered = render_l1_packet(packet)
        recall_query = build_memory_recall_query(user_id='534612161', current_text='@Alyx 任务A的事呢？别光开新分支', l1_packet=packet)
        rendered_with_recall = render_l1_packet(packet, recall_query=recall_query)
        old_related_label = '相关近期' + '上下文:'
        old_user_label = '用户近期' + '上下文:'
        old_group_label = '群聊近期' + '上下文:'
        old_active_state_key = 'active_thread' + '_state'
        assert '当前未结束情景:' not in rendered, 'L1 should not force active thread state into the prompt header'
        assert '记忆使用规则:' not in rendered, 'L1 should not carry the removed evidence-organization rule'
        assert '近期群聊记录:' in rendered_with_recall, 'L1 should render Iris-style segmented recent context'
        assert old_related_label not in rendered_with_recall, 'L1 should not keep the old lexical recall section'
        assert old_user_label not in rendered_with_recall, 'L1 should not keep the old split user tail section'
        assert old_group_label not in rendered_with_recall, 'L1 should not keep the old split group tail section'
        assert '任务A处理完记得回来汇报进展' in rendered_with_recall, 'L1 segmented context should preserve previous unfinished turns'
        assert rendered_with_recall.count('message_id=896368229') == 0, 'L1 should exclude the current user message from prompt tail'
        assert not packet.get(old_active_state_key), 'L1 should not keep old active thread state'
        segments = packet.get('l1_segments') or {}
        assert segments.get('schema_version') == 'qqma_l1_segmented_fifo_v1'
        assert len(segments.get('segment_1_latest') or []) <= 4
        assert (segments.get('inject_messages') or []) == [*(segments.get('segment_2_main') or []), *(segments.get('segment_1_latest') or [])]
        assert 'message_id=2072926756' in rendered, 'user recent renderer should expose short QQ/Snowluma message_id'
        assert 'message_id=qqa-in-' not in rendered, 'user recent renderer must not expose QQA internal message ids'
        assert 'message_id=snowluma-in-' not in rendered, 'user recent renderer must not expose snowluma-prefixed internal ids'
        assert '没有发送回执 id 的本地记录' in rendered, 'v2 temporary memory should preserve assistant turns in the user recent context window'
        assert '【稳定记忆】' not in rendered.split('【稳定记忆】', 1)[0], 'L1 should neutralize v2 stable-memory markers in recent text'
        assert '【长期记忆】' not in rendered.split('【长期记忆】', 1)[0], 'L1 should neutralize v2 long-term markers in recent text'
        assert '稳定记忆(历史发言)' in rendered, 'L1 should preserve marker meaning after neutralizing label syntax'
        assert 'user_id=534612161' in rendered, 'group L1 prompt should keep the current speaker stable user_id when a readable name is shown'
        assert 'group_id=1072756612' not in rendered, 'L1 prompt should not repeat current group_id per message'
        assert 'user_id=998877' in rendered, 'group recent prompt must still identify non-current mixed speakers'
        assert 'user_name=LeonNick' in rendered, 'L1 prompt should render the nickname-preferred readable user_name while preserving stable user_id'

        captured: dict[str, str] = {}
        router.append_turn = lambda *args, **kwargs: None  # type: ignore[assignment]
        router._request_plugin_decision = lambda plugin, operation, payload: captured.update({
            'plugin': plugin,
            'operation': operation,
            'message_id': str(payload.get('message_id') or ''),
            'user_name': str(payload.get('display_name') or payload.get('nickname') or ''),
            'sender_card': str(payload.get('sender_card') or ''),
        }) or {'outcome': 'success'}  # type: ignore[assignment]
        router._append_conversation_turn('534612161', '1072756612', 'user', 'router 写入口透传', message_id='qqa-in-unit', qqa_message_id='1440273785', display_name='Display', sender_card='Card', nickname='Nick')
        assert captured.get('message_id') == '1440273785', 'router recent append path should prefer the short raw QQ message_id'
        assert captured.get('plugin') == 'memory'
        assert captured.get('operation') == 'memory.record_router_turn_context.v1'
        assert captured.get('user_name') == 'Display'
        assert captured.get('sender_card') == 'Card'

        recent_context.record_user_recent_context(
            'instruction-user',
            group_id='',
            scene='private',
            role='user',
            text='确认后继续处理订单',
            message_id='1440273786',
        )
        original_append_user_memory = memory_plugin_module.append_user_memory
        try:
            memory_plugin_module.append_user_memory = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('instruction upgrade must not append stable memory'))  # type: ignore[assignment]
            result = MemoryPlugin().on_message(PluginContext(content='', extras={
                '_qqa_internal_operation': ROUTER_INSTRUCTION_INTERACTION_OPERATION,
                '_qqa_internal_payload': {
                    'user_id': 'instruction-user', 'group_id': '', 'scene': 'private',
                    'role': 'user', 'text': '确认后继续处理订单', 'message_id': '1440273786',
                },
            })).to_legacy()
        finally:
            memory_plugin_module.append_user_memory = original_append_user_memory
        assert isinstance(result, dict) and result.get('decision') == {'outcome': 'success', 'upgraded': True}
        instruction_entries = recent_context.get_user_recent_context('instruction-user', limit=8).get('entries') or []
        assert len(instruction_entries) == 1, 'instruction upgrade must not append a second L1 entry'
        assert instruction_entries[0].get('instruction_interaction') is True

        unmatched_result = MemoryPlugin().on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': ROUTER_INSTRUCTION_INTERACTION_OPERATION,
            '_qqa_internal_payload': {
                'user_id': 'instruction-user', 'group_id': '', 'scene': 'private',
                'role': 'user', 'text': 'a different message must not become an instruction entry', 'message_id': '1440273787',
            },
        })).to_legacy()
        assert isinstance(unmatched_result, dict) and unmatched_result.get('decision') == {'outcome': 'success', 'upgraded': False}
        assert len(recent_context.get_user_recent_context('instruction-user', limit=8).get('entries') or []) == 1

        recent_context.record_user_recent_context(
            'same-text-user',
            group_id='',
            scene='private',
            role='user',
            text='相同文字必须按消息 id 区分',
            message_id='1440273788',
        )
        same_text_wrong_message = MemoryPlugin().on_message(PluginContext(content='', extras={
            '_qqa_internal_operation': ROUTER_INSTRUCTION_INTERACTION_OPERATION,
            '_qqa_internal_payload': {
                'user_id': 'same-text-user', 'group_id': '', 'scene': 'private',
                'role': 'user', 'text': '相同文字必须按消息 id 区分', 'message_id': '1440273789',
            },
        })).to_legacy()
        assert isinstance(same_text_wrong_message, dict) and same_text_wrong_message.get('decision') == {'outcome': 'success', 'upgraded': False}
        same_text_entries = recent_context.get_user_recent_context('same-text-user', limit=8).get('entries') or []
        assert len(same_text_entries) == 1
        assert same_text_entries[0].get('message_id') == '1440273788'
        assert same_text_entries[0].get('instruction_interaction') is not True

        original_request_plugin_decision = router._request_plugin_decision
        dispatched_instruction: dict[str, object] = {}
        try:
            router._request_plugin_decision = lambda plugin, operation, payload: dispatched_instruction.update({
                'plugin': plugin, 'operation': operation, 'payload': payload,
            }) or {'outcome': 'success'}  # type: ignore[assignment]
            assert router._record_arsenal_instruction_interaction(
                {'qqma_unread_instruction_interaction': True},
                user_id='instruction-user', group_id='', user_text='确认后继续处理订单', message_id='1440273786',
            ) is True
            assert dispatched_instruction['plugin'] == 'memory'
            assert dispatched_instruction['operation'] == ROUTER_INSTRUCTION_INTERACTION_OPERATION
            payload = dispatched_instruction['payload']
            assert isinstance(payload, dict) and payload['role'] == 'user' and payload['message_id'] == '1440273786'
            router._request_plugin_decision = lambda *_args, **_kwargs: {'outcome': 'failed'}  # type: ignore[assignment]
            assert router._record_arsenal_instruction_interaction(
                {'qqma_unread_instruction_interaction': True},
                user_id='instruction-user', group_id='', user_text='确认后继续处理订单', message_id='1440273786',
            ) is False
            assert router._record_arsenal_instruction_interaction(
                {'qqma_unread_instruction_interaction': False},
                user_id='instruction-user', group_id='', user_text='确认后继续处理订单', message_id='1440273786',
            ) is False
        finally:
            router._request_plugin_decision = original_request_plugin_decision

        envelope = normalize_snowluma_event({'post_type': 'message', 'message_type': 'private', 'user_id': '534612161', 'message_id': 1440273785, 'message': '入口测试'}, 'private')
        assert str(envelope.get('message_id') or '') == '1440273785', 'Snowluma ingress should expose the short QQ message_id as canonical inbound message_id'
        assert str(((envelope.get('metadata') or {}).get('raw_message_id')) or '') == '1440273785', 'raw Snowluma id should stay only in metadata.raw_message_id'


if __name__ == '__main__':
    main()
