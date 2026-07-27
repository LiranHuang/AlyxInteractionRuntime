from __future__ import annotations

from pathlib import Path
import tempfile
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app import memory_coordinator as coordinator
from qq_agent_service.app.openclaw_persistent_backend import _build_worker_request, _memory_packet_context_lines, _message_text_for_payload
from qq_agent_service.app.router import _build_qqma_prompt_payload


def _fake_profile(user_id: str) -> dict:
    return {
        'user_id': str(user_id),
        'profile_items': [
            {
                'id': 'communication_preference_short',
                'category': 'communication_preference',
                'polarity': 'neutral',
                'text': '偏好简洁、直接回复',
                'confidence': 0.9,
                'importance': 90,
                'status': 'active',
                'updated_at': '2026-07-26T00:00:00+02:00',
                'source': 'unit_seed',
                'update_count': 2,
            },
        ],
        'consolidation': {'source_memory_count': 3},
        'groups_seen': {'111840729': {}},
        'wotb': {'bound_nickname': 'LeonYellow', 'server': 'asia'},
        'roles': {'is_leader': True},
        'affinity': {'score': 101, 'affinity_score': 101, 'trust_score': 100, 'level': 'soulmate'},
    }


def main() -> None:
    original_load = coordinator.load_user_profile
    original_user_recent = coordinator.get_user_recent_context
    original_group_recent = coordinator.get_group_recent_context
    original_index_path = coordinator.memory_semantic_index.semantic_index_path
    original_offline_status = coordinator.memory_offline_organizer.read_status
    original_l3_query = coordinator.memory_offline_organizer.query_l3_candidates
    try:
        tmpdir = tempfile.TemporaryDirectory()
        coordinator.memory_semantic_index.semantic_index_path = lambda: Path(tmpdir.name) / 'memory_l2.sqlite3'  # type: ignore[assignment]
        coordinator.memory_offline_organizer.read_status = lambda: {  # type: ignore[assignment]
            'owner': 'DreamOfflineOrganizer',
            'source_layer': 'L3-prep',
            'status': 'complete',
            'report_path': '/tmp/qqma_memory_offline_report.json',
            'resource_policy': 'single_worker_rss_bounded_not_hot_path',
            'inject_policy': 'not_prompt_fact_source',
            'profile_candidates': 2,
            'review_pending': 1,
        }
        coordinator.memory_offline_organizer.query_l3_candidates = lambda query_text, limit=4: ([{  # type: ignore[assignment]
            'source_layer': 'L3',
            'left_entity': 'Alyx',
            'right_entity': 'WOTB',
            'relation': 'co_mentioned_in_memory_line',
            'evidence_count': 1,
            'source': '/tmp/memory.md:1',
            'evidence_text': 'Alyx 和 WOTB 共同出现在记忆证据中',
            'inject_policy': 'candidate_evidence_only_not_profile_override',
        }], {
            'owner': 'MemoryCoordinator',
            'source_layer': 'L3',
            'status': 'ready',
            'path': str(Path(tmpdir.name) / 'memory_l3.sqlite3'),
            'nodes': 2,
            'edges': 1,
            'events': 1,
            'candidate_limit': limit,
            'injected_candidates': 1,
            'inject_policy': 'candidate_evidence_only_not_profile_override',
        })
        coordinator.load_user_profile = _fake_profile  # type: ignore[assignment]
        coordinator.get_user_recent_context = lambda user_id, limit=8: {  # type: ignore[assignment]
            'enabled': True,
            'user_id': str(user_id),
            'path': f'/tmp/user_recent/{user_id}.md',
            'entries': [
                {'role': 'user', 'scope': 'private', 'group_id': '', 'message_id': 'u1', 'text': '喜欢短回复'},
                {'role': 'assistant', 'scope': 'private', 'group_id': '', 'message_id': 'a1', 'text': '工程测试需要保留验证证据，单一【记忆包】注入'},
                {'role': 'user', 'scope': 'private', 'group_id': '', 'message_id': 'self-current', 'text': '工程测试验证'},
            ],
        }
        coordinator.get_group_recent_context = lambda group_id, limit=12: {  # type: ignore[assignment]
            'enabled': bool(str(group_id or '').strip()),
            'group_id': str(group_id or ''),
            'path': f'/tmp/group_recent/{group_id}.md' if group_id else '',
            'entries': [{'role': 'user', 'group_id': str(group_id or ''), 'user_id': '111', 'message_id': 'g1', 'text': '群里上下文'}] if group_id else [],
        }

        private_packet = coordinator.build_memory_packet(user_id='unit-memory-l2', group_id='', current_text='工程测试验证', task_type='chat')
        assert private_packet['schema_version'] == coordinator.MEMORY_PACKET_SCHEMA_VERSION
        assert private_packet['session'] == {'scope': 'private', 'key': 'private:unit-memory-l2'}, 'private memory key must include user id'
        assert private_packet['contexts']['group_memory_context']['status'] == 'absent_for_private_turn'
        assert private_packet['injection_summary']['profile_items_count'] >= 1
        reconstruction = private_packet['memory_reconstruction']
        assert reconstruction['short_term']['scope'] == 'private'
        assert reconstruction['mid_term']['recent_user_memory_count'] == 3
        semantic_candidates = reconstruction['mid_term']['semantic_candidates']
        semantic_recall_audit = reconstruction['mid_term']['semantic_recall_audit']
        assert reconstruction['mid_term']['semantic_candidates_owner'] == 'MemoryCoordinator'
        assert reconstruction['mid_term']['semantic_candidates_policy'] == 'candidate_only'
        assert semantic_candidates, 'SQLite L2 should return at least one semantic candidate'
        hit = next(item for item in semantic_candidates if item['message_id'] == 'a1')
        assert hit['source_layer'] == 'L2'
        assert hit['inject_policy'] == 'candidate_only'
        assert hit['inject_reason'] == 'sqlite_hybrid_rrf'
        assert hit['rerank_model'] == coordinator.memory_semantic_index.RERANK_MODEL
        assert 'first_stage_score' in hit
        assert '【记忆包】' not in hit['text']
        assert '单一记忆包注入' in hit['text']
        assert all(item['message_id'] != 'self-current' for item in semantic_candidates), 'L2 candidates must not echo the current turn'
        assert semantic_recall_audit['owner'] == 'MemoryCoordinator'
        assert semantic_recall_audit['source_layer'] == 'L2'
        assert semantic_recall_audit['engine'] == coordinator.memory_semantic_index.EMBEDDING_BACKEND
        assert semantic_recall_audit['backend'] == 'sqlite_numpy_vector'
        assert semantic_recall_audit['vector_model'] == coordinator.memory_semantic_index.VECTOR_MODEL
        assert semantic_recall_audit['rerank_model'] == coordinator.memory_semantic_index.RERANK_MODEL
        assert semantic_recall_audit['resource_policy'] == 'hot_path_sqlite_hybrid_topk_bounded'
        assert semantic_recall_audit['top_k'] == coordinator.MEMORY_SEMANTIC_CANDIDATE_LIMIT
        assert semantic_recall_audit['scanned_entries'] >= 3
        assert semantic_recall_audit['eligible_candidates'] >= 1
        assert semantic_recall_audit['injected_candidates'] >= 1
        assert semantic_recall_audit['skipped_current_turn'] == 1
        assert semantic_recall_audit['index_status']['embedding_backend'] == coordinator.memory_semantic_index.EMBEDDING_BACKEND
        assert reconstruction['mid_term']['dream_offline_status']['status'] == 'complete'
        assert reconstruction['mid_term']['l3_graph_status']['status'] == 'ready'
        assert reconstruction['mid_term']['l3_graph_candidates'][0]['source_layer'] == 'L3'
        selected_item = reconstruction['long_term']['selected_profile_items'][0]
        for key in ('id', 'source', 'confidence', 'updated_at', 'update_count', 'polarity', 'status'):
            assert key in selected_item, f'profile_items metadata contract missing {key}'
        assert reconstruction['long_term']['profile_items_audit']['owner'] == 'profile_items[]'
        assert reconstruction['long_term']['profile_items_audit']['conflict_count'] == 0

        group_packet = coordinator.build_memory_packet(user_id='unit-memory-l2', group_id='111840729', current_text='测试', task_type='chat')
        assert group_packet['session'] == {'scope': 'group', 'key': '111840729'}, 'group memory key must be group_id only'
        assert group_packet['injection_summary']['group_recent_entries'] == 1
        assert group_packet['contexts']['user_profile_context']['recent_context_entries'][0]['message_id'] == 'u1'
        assert group_packet['contexts']['user_recent_context']['entries'][-1]['message_id'] == 'self-current'

        payload, context = _build_qqma_prompt_payload(
            base_payload={'task_type': 'chat', 'message_id': 'memory-build-001'},
            task_type='chat',
            current_text='工程测试验证记忆包',
            raw_content='工程测试验证记忆包',
            user_id='unit-memory-l2',
            group_id='111840729',
            display_name='Leon',
            sender_card='Leon',
            nickname='LeonYellow',
            current_speaker={'user_id': 'unit-memory-l2', 'group_id': '111840729', 'card': 'Leon', 'nickname': 'LeonYellow', 'roles': ['owner']},
            recent=[],
        )
        assert payload['memory_packet']['schema_version'] == coordinator.MEMORY_PACKET_SCHEMA_VERSION
        assert payload['memory_injection_summary']['owner'] == 'MemoryCoordinator'
        assert payload['user_profile_context'] is payload['memory_packet']['contexts']['user_profile_context']
        assert context['memory_packet']['session']['key'] == '111840729'

        message = _message_text_for_payload(payload)
        assert message.count('【记忆包】') == 1, 'memory packet label must have one prompt owner'
        assert message.count('三层记忆:') == 1, 'memory reconstruction must have one prompt owner'
        assert '【单用户先前对话记录】' not in message, 'user recent details must not be injected as a parallel prompt owner when memory packet exists'
        assert message.count('short_term_user_recent_turns:') == 1, 'user recent details should render inside the memory packet owner'
        assert 'message_id=a1' in message and '工程测试需要保留验证证据' in message
        assert 'message_id=self-current' not in message, 'memory packet recent detail must not echo the current turn'
        assert 'long_term: selected_profile_items=' in message
        assert 'long_term_profile_items:' not in message, 'profile item text must be rendered only by the user profile block'
        assert '偏好简洁、直接回复' in message, 'profile item text should still appear through the user profile owner'
        memory_block = message.split('【记忆包】', 1)[1].split('【群聊上下文】', 1)[0]
        assert '偏好简洁、直接回复' not in memory_block, 'memory packet must not duplicate prompt-facing profile details'
        assert message.count('【用户画像】') == 1, 'user profile block must remain the single prompt-facing profile owner'
        assert message.count('【用户好感度】') == 1, 'affinity block must remain the single prompt-facing affinity owner'
        assert message.count('mid_term_semantic_candidates:') == 1
        assert message.count('mid_term_l3_graph_candidates:') == 1
        assert 'L2候选/score=' in message
        for backend_field in (
            'owner: MemoryCoordinator',
            'schema_version:',
            'group_memory_status: absent_for_private_turn',
            'mid_term_semantic_recall_audit:',
            'mid_term_dream_offline_status:',
            'mid_term_l3_graph_status:',
            'long_term_profile_items_audit:',
            'policy=candidate_only',
            'reason=sqlite_hybrid_rrf',
            'policy=hot_path_sqlite_hybrid_topk_bounded',
            '/source=',
            '/updates=',
        ):
            assert backend_field not in message, f'backend/audit field should not be prompt-facing: {backend_field}'

        worker_req = _build_worker_request(payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
        assert worker_req['memory_packet']['schema_version'] == coordinator.MEMORY_PACKET_SCHEMA_VERSION
        assert worker_req['memory_injection_summary']['owner'] == 'MemoryCoordinator'

        def broken_user_recent(user_id: str, limit: int = 8) -> dict:
            raise RuntimeError('recent unavailable')

        coordinator.get_user_recent_context = broken_user_recent  # type: ignore[assignment]
        degraded_packet = coordinator.build_memory_packet(user_id='unit-memory-l2', group_id='', current_text='测试', task_type='chat')
        assert 'user_recent_context' in degraded_packet['injection_summary']['degraded_sources'], 'failed memory sources must be explicit'
        assert 'dream_offline_organizer' not in degraded_packet['injection_summary']['degraded_sources'], 'completed Dream offline status should not be degraded'
        assert 'l3_graph' not in degraded_packet['injection_summary']['degraded_sources'], 'ready L3 graph should not be degraded'
        assert any(item['source'] == 'user_recent_context' and item['status'] == 'error' for item in degraded_packet['sources'])
        degraded_message = '\n'.join(_memory_packet_context_lines({
            'memory_packet': degraded_packet,
            'memory_injection_summary': degraded_packet['injection_summary'],
        }))
        assert 'degraded_sources: user_recent_context' in degraded_message
        assert '不要把缺失记忆当成 NO_REPLY 理由' in degraded_message
    finally:
        coordinator.load_user_profile = original_load  # type: ignore[assignment]
        coordinator.get_user_recent_context = original_user_recent  # type: ignore[assignment]
        coordinator.get_group_recent_context = original_group_recent  # type: ignore[assignment]
        coordinator.memory_semantic_index.semantic_index_path = original_index_path  # type: ignore[assignment]
        coordinator.memory_offline_organizer.read_status = original_offline_status  # type: ignore[assignment]
        coordinator.memory_offline_organizer.query_l3_candidates = original_l3_query  # type: ignore[assignment]
        tmpdir.cleanup()


if __name__ == '__main__':
    main()
