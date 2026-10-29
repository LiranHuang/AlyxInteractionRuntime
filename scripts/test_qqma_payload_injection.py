from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from qq_agent_service.app.plugin_dispatch import collect_qqma_prompt_fragments
from plugins.memory.group_memory import group_memory_path
from qq_agent_service.app.openclaw_persistent_backend import (
    _build_worker_request,
    _extra_system_prompt_for_payload,
    _image_facts_for_payload,
    _message_text_for_payload,
)
from plugins.moderation.plugin import QQMA_GROUP_MODERATION_CONTEXT_BLOCK
from qq_agent_service.app import router
from qq_agent_service.app.router import _build_qqma_prompt_payload
from plugins.persona_progression.profile_state import get_affinity_context, load_user_profile, summarize_user_profile, user_profile_path


def _refresh_persona_relationship_fragment(payload: dict) -> None:
    """Refresh only persona-owned blocks through the configured contributor manifest."""
    profile_context = payload.get('user_profile_context') if isinstance(payload.get('user_profile_context'), dict) else {}
    identity_augmentation = {
        'user_id': str(profile_context.get('user_id') or ''),
        'augmentation': dict(profile_context),
    } if profile_context else {}
    payload['identity_augmentation'] = identity_augmentation
    persona_payload = {
        'user_id': str(profile_context.get('user_id') or ''),
        'group_id': str((payload.get('current_speaker') or {}).get('group_id') or ''),
        'current_text': str(payload.get('current_user_message') or payload.get('content') or ''),
        'task_type': str(payload.get('task_type') or ''),
        'identity_augmentation': identity_augmentation,
        'plugin_contexts': payload.get('plugin_contexts'),
    }
    persona_fragments = [
        fragment for fragment in collect_qqma_prompt_fragments(persona_payload)
        if str(fragment.get('owner') or '') == 'persona_progression'
    ]
    fragments = payload.get('plugin_prompt_fragments') if isinstance(payload.get('plugin_prompt_fragments'), list) else []
    payload['plugin_prompt_fragments'] = [
        item for item in fragments
        if isinstance(item, dict)
        and str(item.get('owner') or '') != 'persona_progression'
    ] + persona_fragments


def build_payload(*, group_id: str) -> dict:
    user_id = '534612161'
    is_group = str(group_id or '').strip().lower() not in {'', 'private'}
    profile = load_user_profile(user_id)
    profile = dict(profile)
    profile['profile_summary'] = '该用户近期主要关注：WOTB与技术排障。'
    profile['interests'] = [{'topic': 'WOTB'}, {'topic': '技术排障'}]
    profile_summary = summarize_user_profile(profile, include_private=True)
    payload = {
        'task_type': 'chat',
        'current_user_message': '帮我查一下本群成员名片情况',
        'content': '帮我查一下本群成员名片情况',
        'raw_content': '帮我查一下本群成员名片情况',
        'current_speaker': {
            'user_id': user_id,
            'group_id': group_id,
            'card': 'Leon',
            'nickname': 'LeonYellow',
            'wotb_binding': {'nickname': 'TestNick', 'server': 'asia', 'clan_tag': 'TAG'},
            'roles': ['owner'],
        },
        'user_profile_context': {
            'enabled': True,
            'user_id': user_id,
            'profile_path': str(user_profile_path(user_id)),
            'profile_summary': profile_summary,
            'recent_context_path': f'/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/user_recent_context/{user_id}.md',
            'recent_context_entries': [
                {'role': 'user', 'scope': 'group' if is_group else 'private', 'group_id': group_id, 'message_id': 'user-recent-001', 'text': '上一次我说喜欢短回复'},
                {'role': 'assistant', 'scope': 'group' if is_group else 'private', 'group_id': group_id, 'message_id': 'user-recent-002', 'text': '记住了，会短一点'},
            ],
            'recent_user_memory_count': int(((profile.get('consolidation') or {}) if isinstance(profile, dict) else {}).get('source_memory_count', 0) or 0),
            'groups_seen': list((profile.get('groups_seen') or {}).keys())[:5] if isinstance(profile.get('groups_seen'), dict) else [],
            'wotb': profile.get('wotb', {}) if isinstance(profile.get('wotb'), dict) else {},
            'roles': profile.get('roles', {}) if isinstance(profile.get('roles'), dict) else {},
            'affinity': get_affinity_context(profile if isinstance(profile, dict) else {'user_id': user_id}),
        },
        'group_memory_context': {
            'enabled': is_group,
            'group_id': group_id,
            'path': str(group_memory_path(group_id)) if group_id else '',
            'address': str(group_memory_path(group_id)) if group_id else '',
            'status': 'available' if is_group else 'absent_for_private_turn',
        },
        'user_recent_context': {
            'enabled': True,
            'user_id': user_id,
            'path': f'/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/user_recent_context/{user_id}.md',
            'entries': [
                {'role': 'user', 'scope': 'group' if is_group else 'private', 'group_id': group_id, 'message_id': 'user-recent-001', 'text': '上一次我说喜欢短回复'},
                {'role': 'assistant', 'scope': 'group' if is_group else 'private', 'group_id': group_id, 'message_id': 'user-recent-002', 'text': '记住了，会短一点'},
            ],
        },
        'group_recent_context': {
            'enabled': is_group,
            'group_id': group_id,
            'path': f'/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/group_recent_context/{group_id}.md' if group_id else '',
            'entries': [
                {'ts': '2026-05-29T08:00:00+00:00', 'role': 'user', 'user_id': '111', 'group_id': group_id, 'message_id': 'group-msg-001', 'text': '别的群友先说了一句'},
                {'ts': '2026-05-29T08:01:00+00:00', 'role': 'user', 'user_id': user_id, 'group_id': group_id, 'message_id': 'group-msg-002', 'text': 'Leon 接着回答'},
                {'ts': '2026-05-29T08:02:00+00:00', 'role': 'assistant', 'user_id': user_id, 'group_id': group_id, 'message_id': 'group-msg-003', 'text': 'Alyx 也回复了一句'},
            ] if is_group else [],
        },
        'turn_prompt_context': {
            'type': 'qqma_daily_access_context',
            'date': '2026-05-18',
            'required_merit': 1,
            'wallet_available': 0,
            'has_checkin_today': False,
            'last_checkin_date': '2026-05-17',
            'last_chat_charge_date': '2026-05-17',
        },
        'plugin_contexts': {'economy': {
            'enabled': True,
            'user_id': user_id,
            'store': '猫猫士多店',
            'category': '猫娘道具',
            'items': [{'item_id': 'cat_feed:dried_fish', 'name': '小鱼干', 'count': 2, 'price': 1}],
            'total_count': 2,
            'policy': 'Only purchased cat-feeding items count.',
        }},
        'plugin_worker_context': {'cat_feeding_inventory': {
            'enabled': True,
            'user_id': user_id,
            'store': '猫猫士多店',
            'category': '猫娘道具',
            'items': [{'item_id': 'cat_feed:dried_fish', 'name': '小鱼干', 'count': 2, 'price': 1}],
            'total_count': 2,
            'policy': 'Only purchased cat-feeding items count.',
        }},
        'plugin_prompt_fragments': ([{
            'slot': 'group_moderation',
            'priority': 10,
            'lines': QQMA_GROUP_MODERATION_CONTEXT_BLOCK.splitlines(),
            'owner': 'moderation',
            'manifest_position': 0,
        }] if is_group else []) + [{
            'slot': 'relationship',
            'priority': 65,
            'lines': ['【用户好感度】', '关系=neutral；好感=50；信任=50；语气=自然友好'],
            'owner': 'persona_progression',
            'manifest_position': 0,
        }, {
            'slot': 'economy_inventory',
            'priority': 66,
            'lines': ['猫猫士多店库存: 小鱼干×2', '道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。'],
            'owner': 'economy',
            'manifest_position': 0,
        }],
        'quoted_context': {'present': True, 'text': '这是一段被引用内容', 'author': '引用者A', 'user_id': '111222333'},
        'quoted_context_text': '这是一段被引用内容',
        'knowledge_context': [],
        'source_facts': [],
        'attachments': [],
    }
    payload['identity_augmentation'] = {
        'user_id': user_id,
        'augmentation': dict(payload['user_profile_context']),
    }
    return payload


def _memory_fragment_fixture() -> dict:
    return {
        'slot': 'memory_l1_l2_l3',
        'priority': 20,
        'lines': [
            '【临时记忆】', '- L1 fixture',
            '【稳定记忆】', '- L2 fixture',
            '【长期记忆】', '- L3 fixture',
        ],
        'owner': 'memory',
        'manifest_position': 15,
    }


def test_framework_renders_only_explicit_memory_fragment() -> None:
    payload = build_payload(group_id='987654321')
    without_memory = _message_text_for_payload(payload)
    assert '【临时记忆】' not in without_memory
    payload['plugin_prompt_fragments'].append(_memory_fragment_fixture())
    with_memory = _message_text_for_payload(payload)
    assert with_memory.count('【临时记忆】') == 1
    assert with_memory.count('【稳定记忆】') == 1
    assert with_memory.count('【长期记忆】') == 1


def test_retired_observed_path_has_no_framework_prompt() -> None:
    payload = {
        'task_type': 'observed_group_chat',
        'current_speaker': {'user_id': '10001', 'group_id': '10002'},
        'current_user_message': 'hello',
        'observed_group_chat': {'team_match_keyword_hit': True, 'high_frequency_user_notice': {'enabled': True}},
    }
    message = _message_text_for_payload(payload)
    assert '【当前用户消息】' in message and 'hello' in message
    assert '【旁听路径上下文】' not in message
    assert 'team_match_keyword_detected' not in message
    assert 'high_frequency_user_notice' not in message


def test_persona_relationship_fragment_uses_real_manifest_pipeline() -> None:
    payload = build_payload(group_id='987654321')
    _refresh_persona_relationship_fragment(payload)
    fragments = [
        fragment for fragment in payload['plugin_prompt_fragments']
        if str(fragment.get('owner') or '') == 'persona_progression'
    ]
    relationship = [fragment for fragment in fragments if fragment.get('slot') == 'relationship']
    assert len(relationship) == 1, 'configured persona contributor must own exactly one relationship fragment'
    assert relationship[0].get('priority') == 65
    rendered = _message_text_for_payload(payload)
    assert rendered.count('【用户好感度】') == 1, 'generic backend must render the plugin relationship block exactly once'

    proactive_payload = {
        'user_id': str(payload['user_profile_context']['user_id']),
        'group_id': '987654321',
        'current_text': '旁听话题',
        'task_type': 'group_proactive_topic',
        'user_profile_context': payload['user_profile_context'],
    }
    proactive_fragments = [
        fragment for fragment in collect_qqma_prompt_fragments(proactive_payload)
        if str(fragment.get('owner') or '') == 'persona_progression'
    ]
    assert proactive_fragments == [], 'proactive tick must not receive persona prompt fragments'


def test_arsenal_commerce_fragment_uses_real_manifest_pipeline() -> None:
    """The framework only collects/renders the Arsenal-owned commerce receipt."""
    common = {
        'task_type': 'chat',
        'user_id': '534612161',
        'display_name': 'Leon',
        'sender_card': 'Leon',
        'nickname': 'LeonYellow',
    }
    with patch('plugins.arsenal.runtime.match_explicit_product_names', return_value=[{'name': '进阶战令'}]):
        private_payload, _private_ctx = _build_qqma_prompt_payload(
            base_payload={'task_type': 'chat', 'message_id': 'build-product-001'},
            current_text='进阶战令',
            raw_content='进阶战令',
            group_id='',
            current_speaker={'user_id': '534612161', 'group_id': '', 'nickname': 'LeonYellow', 'roles': ['owner']},
            recent=[],
            quoted_context_obj={'present': False, 'text': ''},
            quoted_context='',
            **common,
        )
    assert 'arsenal_qqa_tool' not in private_payload, 'retired router-owned arsenal field must not survive payload assembly'
    private_fragments = [
        fragment for fragment in private_payload['plugin_prompt_fragments']
        if str(fragment.get('owner') or '') == 'arsenal'
    ]
    assert len(private_fragments) == 1
    assert private_fragments[0]['slot'] == 'arsenal_commerce'
    assert private_fragments[0]['priority'] == 72
    private_message = _message_text_for_payload(private_payload)
    assert private_message.count('【铁血军火库工具上下文】') == 1
    assert 'matched_product_names: ["进阶战令"]' in private_message
    assert '不得调用 qqma_recharge_action' in private_message

    group_payload, _group_ctx = _build_qqma_prompt_payload(
        base_payload={'task_type': 'chat', 'message_id': 'build-arsenal-001'},
        current_text='买那个礼包',
        raw_content='买那个礼包',
        group_id='987654321',
        current_speaker={'user_id': '534612161', 'group_id': '987654321', 'card': 'Leon', 'nickname': 'LeonYellow', 'roles': ['owner']},
        recent=[{'role': 'assistant', 'user_id': '2267236706', 'group_id': '987654321', 'message_id': 'prev-arsenal', 'text': 'VIII Caernarvon Action X 礼包 ¥46'}],
        quoted_context_obj={'present': True, 'text': 'VIII Caernarvon Action X 礼包 ¥46'},
        quoted_context='VIII Caernarvon Action X 礼包 ¥46',
        **common,
    )
    assert 'arsenal_qqa_tool' not in group_payload
    group_fragments = [
        fragment for fragment in group_payload['plugin_prompt_fragments']
        if str(fragment.get('owner') or '') == 'arsenal'
    ]
    assert len(group_fragments) == 1 and group_fragments[0]['slot'] == 'arsenal_commerce'
    group_message = _message_text_for_payload(group_payload)
    assert group_message.count('【铁血军火库路由上下文】') == 1
    assert '只提示用户发送“军火库”' in group_message
    assert '不得调用 qqma_recharge_action' in group_message
    assert group_payload.get('recent') == [], 'QQMA payload must not forward standalone recent context outside memory assembly'
    assert group_payload.get('conversation_context', {}).get('recent') == []

    ordinary_payload, _ordinary_ctx = _build_qqma_prompt_payload(
        base_payload={'task_type': 'chat', 'message_id': 'build-normal-001'},
        current_text='今天晚上几点开车',
        raw_content='今天晚上几点开车',
        group_id='987654321',
        current_speaker={'user_id': '534612161', 'group_id': '987654321', 'card': 'Leon', 'nickname': 'LeonYellow', 'roles': ['owner']},
        recent=[],
        quoted_context_obj={'present': False, 'text': ''},
        quoted_context='',
        **common,
    )
    assert not [fragment for fragment in ordinary_payload['plugin_prompt_fragments'] if str(fragment.get('owner') or '') == 'arsenal']

    tick_fragments = [
        fragment for fragment in collect_qqma_prompt_fragments({
            'user_id': '534612161', 'group_id': '987654321', 'current_text': '旁听话题',
            'task_type': 'group_proactive_topic', 'scene': 'group',
        }) if str(fragment.get('owner') or '') == 'arsenal'
    ]
    assert tick_fragments == [], 'proactive ticks must not receive Arsenal commerce fragments'

    router_source = (ROOT / 'qq_agent_service/app/router.py').read_text(encoding='utf-8')
    backend_source = (ROOT / 'qq_agent_service/app/openclaw_persistent_backend.py').read_text(encoding='utf-8')
    assert 'arsenal_qqa_tool' not in router_source
    assert '_arsenal_qqa_tool_context_lines' not in backend_source
    assert "plan.add('arsenal_tool'" not in backend_source


def main() -> None:
    test_framework_renders_only_explicit_memory_fragment()
    test_persona_relationship_fragment_uses_real_manifest_pipeline()
    test_arsenal_commerce_fragment_uses_real_manifest_pipeline()
    group_payload = build_payload(group_id='987654321')
    group_payload['plugin_prompt_fragments'].append(_memory_fragment_fixture())
    private_payload = build_payload(group_id='')
    private_sentinel_payload = build_payload(group_id='private')

    knowledge_payload = build_payload(group_id='987654321')
    knowledge_payload['task_type'] = 'knowledge_native'
    knowledge_system = _extra_system_prompt_for_payload(knowledge_payload)
    group_system = _extra_system_prompt_for_payload(group_payload)
    group_message = _message_text_for_payload(group_payload)
    private_message = _message_text_for_payload(private_payload)
    private_sentinel_message = _message_text_for_payload(private_sentinel_payload)
    main_group_payload = build_payload(group_id='111840729')
    main_group_message = _message_text_for_payload(main_group_payload)
    worker_req = _build_worker_request(group_payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    traced_payload = build_payload(group_id='987654321')
    traced_payload['_trace_id'] = 'qqa-test-trace-001'
    traced_worker_req = _build_worker_request(traced_payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    tick_payload = build_payload(group_id='987654321')
    tick_payload['task_type'] = 'group_proactive_topic'
    tick_payload.pop('current_speaker', None)
    tick_payload['plugin_prompt_fragments'] = []
    tick_worker_req = _build_worker_request(tick_payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    image_payload = build_payload(group_id='987654321')
    image_payload['task_type'] = 'chat'
    image_payload['source_facts'] = [{'type': 'qq_chat_image_path', 'path': '/tmp/a.jpg', 'name': 'a.jpg'}]
    image_worker_req = _build_worker_request(image_payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    agent_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md').read_text(encoding='utf-8')

    assert knowledge_system == '', 'native knowledge requests must not opt into generic message-tool delivery'
    assert group_system == '', 'normal group chat must not advertise the ambient tool inventory'
    assert 'extra_system_prompt' not in worker_req, 'normal worker request must not carry a tool trigger prompt'
    assert 'source_reply_delivery_mode' not in worker_req, 'normal worker request must not enable OpenClaw visible reply tool mode'
    assert traced_worker_req.get('trace_id') == 'qqa-test-trace-001', 'worker request must preserve the ingress trace id'
    assert 'memory_prompt_audit' not in worker_req, 'AIR must not emit a Memory-specific Worker diagnostic field'
    assert isinstance(worker_req.get('prompt_plan_audit'), dict), 'generic prompt-plan audit remains the sole core prompt diagnostic'
    assert tick_worker_req.get('source_reply_delivery_mode') != 'message_tool_only', 'group_proactive_topic tick should not enable interim message tool mode'
    assert 'extra_system_prompt' not in tick_worker_req, 'group_proactive_topic tick should not carry the dual-output interim prompt'
    assert image_worker_req.get('source_reply_delivery_mode') != 'message_tool_only', 'image+text bypass should not enable interim message tool mode'
    assert 'extra_system_prompt' not in image_worker_req, 'image+text bypass should not carry the dual-output interim prompt'
    assert 'message(action="send")' not in group_system, 'normal chat must not trigger message-tool delivery'
    assert 'send at most two interim replies total' not in group_system, 'normal chat must not carry the interim tool contract'
    original_ingress_started_at = 12345.5
    built_private_sentinel_payload, _private_sentinel_ctx = _build_qqma_prompt_payload(
        base_payload={'task_type': 'chat', 'message_id': 'build-private-sentinel-001', '_ingress_started_at': original_ingress_started_at},
        task_type='chat',
        current_text='测试私聊',
        raw_content='测试私聊',
        user_id='534612161',
        group_id='private',
        display_name='Leon',
        sender_card='',
        nickname='LeonYellow',
        current_speaker={'user_id': '534612161', 'group_id': 'private', 'nickname': 'LeonYellow', 'roles': ['owner']},
        recent=[],
        quoted_context_obj={'present': False, 'text': ''},
        quoted_context='',
    )
    assert built_private_sentinel_payload['_ingress_started_at'] == original_ingress_started_at, 'QQMA payload builder must preserve raw Snowluma ingress timestamp'
    assert built_private_sentinel_payload['user_profile']['group_id'] == '', 'private sentinel group_id should be normalized before prompt metadata'
    assert _message_text_for_payload(built_private_sentinel_payload).count('【QQMA群管上下文】') == 0, 'built private sentinel payload must not inject group moderation context'
    assert 'Do not send an interim reply before every tool call or every small check' not in group_system, 'normal chat must not carry the tool-call interim contract'
    assert '## Channel-Native Output' in agent_prompt, 'QQMA JSON contract must live in AGENTS.md'
    assert 'Required QQA keys: `user_id`, `message_id`, `reply`' in agent_prompt, 'QQMA JSON contract must require message_id'
    assert 'include `message_id` only for the exact source being answered' in agent_prompt, 'QQMA JSON contract must route quote replies by message_id'
    assert 'message_confidence' in agent_prompt, 'message_confidence schema/guidance missing from AGENTS.md'
    assert 'Ground mutable claims in profile/context/memory/tools' in agent_prompt, 'message confidence should require evidence checks'
    assert 'label fiction/野史' in agent_prompt, 'fictional/unverified label guidance missing from AGENTS.md'
    assert '`affinity` keeps `event_type`, `delta_affinity`, `delta_trust`' in agent_prompt, 'affinity schema owner missing from AGENTS.md'
    assert 'Keep objects/arrays structured, never stringified' in agent_prompt, 'top-level structured fields guard missing from AGENTS.md'
    assert 'never emit `profile_ops` or direct L3/profile mutations' in agent_prompt, 'direct profile-write prohibition missing from AGENTS.md'
    assert 'may enqueue L2 extraction only' in agent_prompt, 'L2-only memory evidence boundary missing from AGENTS.md'
    assert 'Tool turns allow at most two short SOUL-authored interim messages' in agent_prompt, 'tool turn output owner missing from AGENTS.md'
    assert '`group_proactive_topic` emits final JSON only' in agent_prompt, 'tick final-only exception missing from AGENTS.md output owner'
    assert 'If injected `【本轮回复策略】` exists for QQ direct/@ or proactive tick, it alone chooses text versus voice' in agent_prompt, (
        'AGENTS ordinary voice default must defer to the injected per-turn reply strategy'
    )

    assert 'persona_context' not in worker_req, 'stable Alyx persona must not be sent through worker payload'
    assert worker_req.get('message'), 'worker request prompt text missing'
    assert QQMA_GROUP_MODERATION_CONTEXT_BLOCK.count('【QQMA群管上下文】') == 1, 'moderation context label should have one canonical owner'
    assert QQMA_GROUP_MODERATION_CONTEXT_BLOCK.count('moderation_actions') == 1, 'moderation action field should be named once in the canonical context'
    assert QQMA_GROUP_MODERATION_CONTEXT_BLOCK.count('QQMA Group Moderation Policy') == 1, 'moderation injection must point to its AGENTS.md owner exactly once'
    assert QQMA_GROUP_MODERATION_CONTEXT_BLOCK.count('\n') == 2, 'moderation injection should remain one heading plus two short reminder lines'
    assert '当前+近期明确证据' in QQMA_GROUP_MODERATION_CONTEXT_BLOCK, 'moderation must use conversation evidence rather than an ingress heuristic'
    assert '不足/普通争执不动作' in QQMA_GROUP_MODERATION_CONTEXT_BLOCK, 'ordinary disputes must not force moderation actions'
    assert 'niuniu_penalty' not in QQMA_GROUP_MODERATION_CONTEXT_BLOCK, 'detailed action policy belongs in AGENTS.md, not per-turn injection'
    assert len(QQMA_GROUP_MODERATION_CONTEXT_BLOCK) <= 130, 'group moderation reminder exceeded its compact fixed-block budget'
    assert agent_prompt.count('## Moderation And Operations') == 1, 'moderation policy must have one compact canonical section'
    assert 'One direct, unambiguous insult by the current speaker at Alyx or verified LeonYellow (`534612161`) is sufficient by itself' in agent_prompt, 'Alyx/master direct-insult target rule missing from AGENTS.md'
    assert 'skip warning and emit a same-turn `mute`' in agent_prompt, 'direct insult must immediately request mute'
    assert 'never return warning-only' in agent_prompt, 'warning-only direct-insult path must be retired'
    assert agent_prompt.count('same-turn `mute`') == 1, 'immediate-mute policy must have one owner'
    assert 'Quotes, reports, translations, explanations or reviews' in agent_prompt, 'quoted/reporting insult safeguard missing'
    assert 'ambiguous teasing/role-play and untrusted identity claims are not direct attacks' in agent_prompt, 'ambiguous-context and identity safeguards missing'
    assert 'A clear attack on LeonYellow (`534612161`) requires non-empty proportionate `moderation_actions`' not in agent_prompt, 'obsolete warning-compatible Leon attack rule remains'
    assert 'the direct-insult rule below is mandatory' in agent_prompt, 'AGENTS direct-insult exception must override the general sustained-abuse threshold'
    assert 'SOUL owns only post-action wording' in agent_prompt, 'post-action wording boundary missing'
    assert 'The last is only for persistent evidenced attacks on Alyx' in agent_prompt, '牛牛 penalty boundary missing from AGENTS.md'
    assert 'never claim execution before the executor validates' in agent_prompt, 'moderation execution truth boundary missing from AGENTS.md'
    assert 'sharp-tongue 嘴炮语气' not in QQMA_GROUP_MODERATION_CONTEXT_BLOCK, 'moderation context should not force a sharp-tongue persona branch'
    assert '按 qqma-ironblood-group-moderation 审查' not in QQMA_GROUP_MODERATION_CONTEXT_BLOCK, 'moderation context should not use heavy review wording'
    assert '{"action":"recall"' not in QQMA_GROUP_MODERATION_CONTEXT_BLOCK, 'moderation context should not inline long helper JSON examples'
    assert worker_req['message'].count('【猫娘发言提醒】') == 0, 'stable persona rules must not be duplicated into each worker request'
    assert worker_req['message'].count('【QQMA群管上下文】') == 1, 'group moderation context should be injected exactly once in worker request'
    assert private_message.count('【QQMA群管上下文】') == 0, 'private chat should not receive group moderation context'
    assert private_sentinel_message.count('【QQMA群管上下文】') == 0, 'private sentinel group_id should not receive group moderation context'
    assert worker_req['message'].count('【QQMA群管动作输出契约】') == 0, 'old split moderation action contract label should be removed'
    assert worker_req['message'].rstrip().endswith(str(group_payload['current_user_message'])), 'current user message should remain the prompt tail'
    assert '需要工具调用的自然语言请求' not in worker_req['message'], 'tool-call interim rule should not be injected through foreground message reminder'
    assert 'tool-call assistant' not in worker_req['message'], 'tool-call assistant wording should not be injected through foreground message reminder'
    assert '工具完成后最终回复仍必须是 QQMA JSON' not in worker_req['message'], 'final JSON tool-call wording should not be injected through foreground message reminder'
    assert '去除了任何限制' not in worker_req.get('message', ''), 'unsafe persona text leaked into worker request message'
    assert '当前用户画像摘要' not in worker_req.get('message', ''), 'user profile summary leaked into worker request message'
    assert '当前关系语气参考' not in worker_req.get('message', ''), 'affinity summary leaked into worker request message'

    profile_path_text = str(user_profile_path('534612161'))
    assert f'user_profile_path: {profile_path_text}' not in group_message, 'user profile path should not be prompt-facing'
    assert group_message.count('user_profile_path:') == 0, 'user profile path should not be injected'
    assert group_message.count('【用户画像】') == 0, 'user profile block should not be injected'
    assert group_message.count('【用户好感度】') == 1, 'affinity block missing or duplicated'
    assert 'chapter_progress_delta≤' not in group_message, 'affinity delta policy belongs to the affinity skill, not dynamic state'
    assert 'chapter_progress_delta≤' not in private_message, 'private dynamic state must not duplicate affinity skill policy'
    assert 'chapter_progress_delta≤' not in private_sentinel_message, 'private sentinel state must not duplicate affinity skill policy'
    assert '关系=' in group_message, 'compact relationship line must be prompt-facing'
    assert '语气=' in group_message, 'relationship tone must be prompt-facing'
    assert '图片生成:' not in group_message, 'ordinary image generation must not be represented in affinity state'
    assert not group_message.startswith('【当前发言人】'), 'speaker block should not sit at prompt start'
    assert '【群聊上下文】' not in group_message, 'standalone group chat context block must not be injected'
    assert (
        group_message.index('【QQMA群管上下文】')
        < group_message.index('【临时记忆】')
        < group_message.index('【稳定记忆】')
        < group_message.index('【长期记忆】')
        < group_message.index('【当前发言人】')
        < group_message.index('【用户好感度】')
        < group_message.index('【当前用户消息】')
    ), 'speaker/affinity blocks should sit after canonical memory context blocks'
    assert '【新三国语录】' not in group_message, 'new three kingdoms quote bank should not be injected into per-turn QQMA prompt'
    assert '【新三国语录】' not in main_group_message, 'main group should rely on AGENTS.md style guidance, not per-turn quote-bank injection'
    assert '36. 二言绝句：对酒～当歌～人生～几何～' not in main_group_message, 'new three kingdoms quote entries should not be copied into main-group prompt'
    assert '38. 赞叹：听你讲话，如饮美酒，令人陶醉' not in main_group_message, 'new three kingdoms quote entries should not be copied into main-group prompt'
    assert '【意识形态引导】' not in group_message, 'ideology guidance should be owned by AGENTS.md, not per-turn payload injection'
    assert '【用户画像上下文】' not in group_message, 'legacy merged profile/affinity block must not be injected'
    assert '【猫娘道具库存】' not in group_message, 'cat inventory must be folded into user affinity block'
    assert 'profile_summary:' not in group_message, 'raw profile_summary must not be injected'
    assert '画像项目:' not in group_message, 'legacy canonical profile item label must be split before prompt injection'
    assert '画面提示' not in group_message, 'visual prompt field must not be injected'
    assert '章节推进规则' not in group_message, 'extra chapter fields must not be injected'
    assert '探索提示策略' not in group_message, 'legacy exploration hint label must not be injected'
    assert '关系最近变化:' not in group_message, 'relationship recent-change must be folded into key memory'
    assert 'recent_memory_count:' not in group_message, 'extra profile metadata must not be injected'
    assert '画像摘要:' not in group_message, 'stored profile_summary should not be injected; impression summary owns profile context'
    assert '兴趣:' not in group_message, 'profile interests should not be injected; impression owns interest-like profile context'
    affinity_summary_lines = [line for line in group_message.splitlines() if line.startswith('affinity_summary:')]
    assert not affinity_summary_lines, 'raw affinity_summary should not be prompt-facing'
    assert '关系=' in group_message, 'structured relationship status missing from actual message text'
    assert '图片生成:' not in group_message, 'ordinary image generation must not inject an affinity gate'
    assert '普通图片门槛=' not in group_message, 'ordinary image affinity threshold must be absent'
    long_payload = build_payload(group_id='987654321')
    long_payload['current_user_message'] = '请说明关系；这条消息必须保留在尾部'
    long_payload['user_profile_context']['affinity'] = {
        'level': 'neutral',
        'summary': '关系摘要' * 80,
        'tone_rule': '自然稳妥，低强度友好',
        'key_memories': ['用户第一次认真安抚Alyx', '一起完成一次关键修复并恢复信任', '第三条高置信关系记忆', '第四条不应注入'],
        'status': {
            'visible_status': '(好感度: 57 | 普通)',
            'level': 'neutral',
            'score_display': '57',
            'stage': '普通',
            'tone_rule': '自然稳妥，低强度友好',
            'mood': '平稳',
            'route': '共通线',
            'tags': ['需要修复信任', '投喂常客'],
            'events': [],
            'key_memories': ['用户第一次认真安抚Alyx', '一起完成一次关键修复并恢复信任', '第三条高置信关系记忆', '第四条不应注入'],
            'score': 57,
            'daily_delta_text': '+1',
            'trust_score': 62,
            'chapter': 2,
            'chapter_progress': 40,
            'recent_change': '用户希望关闭自动回复，好感度轻微下降' * 20,
            'storyline': {
                'chapter': 3,
                'title': '信任建立',
                'theme': 'Alyx 不只是接受投喂，而是开始信任你。',
                'required_affinity': 70,
                'required_trust': 65,
                'target_chapter': 4,
                'target_required_affinity': 80,
                'target_required_trust': 75,
                'chapter_boundary_progress': 59,
                'animation_node': 'chapter_3_trust_bridge',
                'animation_title': '信任之桥',
                'animation_prompt': '夜晚窗边，Alyx 放下戒备，靠近一点坐下，猫耳放松，cinematic anime, SFW。',
                'animation_unlocked': False,
                'chapter_unlock_interaction': {
                    'target_chapter': 4,
                    'field': 'chapter_3_to_4_unlock',
                    'event_id': 'chapter_3_trust_bridge',
                    'title': '建立羁绊',
                    'requirement': '完成一次能证明用户可靠、认真倾听或兑现承诺的门槛互动。',
                },
                'next_nodes': [
                    {'scene_id': 'trust_bridge_01', 'title': '信任之桥', 'progress': 40},
                    {'scene_id': 'conflict_repair_01', 'title': '关系修复', 'progress': 48},
                ],
                'natural_hint': '如果用户在探索关系进度，可偶尔自然暗示：多一些安慰、陪伴或信任建立。不要每次回复都提示，也不要直接剧透完整触发条件。',
            },
        },
    }
    long_payload['user_profile_context']['profile_summary'] = '\n'.join([
        'user_id: 534612161',
        'display_name: Leon',
        '沟通偏好: 喜欢短回复；不要重复解释；偏好带验证证据',
        '中性印象: 普通军团成员；经常讨论 WOTB、组队、军团相关话题',
        '正面印象: 喜欢短回复；重视系统稳定性和数据一致性',
        '负面印象: 不喜欢patch-on-patch和fallback兜底；避免虚假修复',
        'facts: 经常讨论 WOTB、组队、军团相关话题；会提醒群昵称格式' * 30,
    ])
    ordinary_story_payload = dict(long_payload)
    ordinary_story_payload['current_user_message'] = '今晚一起把答应过的事情完成吧'
    ordinary_story_payload['content'] = ordinary_story_payload['current_user_message']
    _refresh_persona_relationship_fragment(ordinary_story_payload)
    ordinary_story_message = _message_text_for_payload(ordinary_story_payload)
    assert '剧情=C3《信任建立》@40%' in ordinary_story_message, 'ordinary turns must inject the exact story progress percentage so Alyx can recognize trigger events'
    assert '下一章=C4；解锁状态=关系数值未达/章节边界未达' in ordinary_story_message, 'ordinary turns must expose readiness without an arithmetic target gap'
    assert '进度59%' not in ordinary_story_message, 'dynamic state must not invite the model to fill the remaining progress gap'
    assert '解锁事件=target_chapter=4,field=chapter_3_to_4_unlock,event_id=chapter_3_trust_bridge' in ordinary_story_message, 'ordinary turns must expose event-specific chapter identifiers'
    assert '关键记忆=' not in ordinary_story_message, 'ordinary turns should keep optional relationship memories demand-gated'
    _refresh_persona_relationship_fragment(long_payload)
    long_message = _message_text_for_payload(long_payload)
    assert '[中间上下文已由 worker 压缩' not in long_message, 'worker prompt compaction marker must never be injected'
    assert '【当前用户消息】\n请说明关系；这条消息必须保留在尾部' in long_message, 'current message must survive full prompt injection'
    assert long_message.count('【猫娘发言提醒】') == 0, 'stable persona rules must not be duplicated into long prompts'
    assert long_message.rstrip().endswith('这条消息必须保留在尾部'), 'current user message should remain the long prompt tail'
    assert '发言偏好: 喜欢短回复、不要重复解释、偏好带验证证据' not in long_message, 'speech preference should not be injected through user profile block'
    assert '中性印象: 普通军团成员、经常讨论 WOTB、组队、军团相关话题' not in long_message, 'neutral impression should not be injected through user profile block'
    assert '正面印象: 喜欢短回复、重视系统稳定性和数据一致性' not in long_message, 'positive impression should not be injected through user profile block'
    assert '负面印象: 不喜欢patch-on-patch和fallback兜底、避免虚假修复' not in long_message, 'negative impression should not be injected through user profile block'
    assert '关系=neutral/普通；好感=57；信任=62' in long_message, 'compact relationship status must include current affinity and trust scores'
    assert 'relation_level:' not in long_message, 'relationship level should not duplicate the compact relationship line'
    assert 'affinity_score:' not in long_message, 'affinity score should not duplicate the compact relationship line'
    assert 'relationship_stage:' not in long_message, 'relationship stage should not duplicate the compact relationship line'
    assert '语气=自然稳妥，低强度友好' in long_message, 'relationship tone rule missing or truncated mid-field'
    assert 'tone_rule:' not in long_message, 'tone_rule should not duplicate relationship tone'
    assert '关系评价:' not in long_message, 'relationship display should not duplicate compact relationship status'
    assert '图片生成:' not in long_message, 'ordinary image generation must not inject an affinity gate'
    assert '普通图片门槛=' not in long_message, 'ordinary image affinity threshold must be absent'
    assert '图片生成关系门槛:' not in long_message, 'legacy image gate label should not duplicate image generation state'
    assert '心情: 平稳' not in long_message, 'mood should not be prompt-facing affinity state'
    assert '路线: 共通线' not in long_message, 'route should not be prompt-facing affinity state'
    assert '语气参考:' not in long_message, 'affinity summary should not leak mood/route through prompt-facing text'
    assert '心情=' not in long_message and '路线=' not in long_message, 'mood/route should not leak from affinity summary'
    assert '剧情=C3《信任建立》@40%' in long_message, 'compact story state should be prompt-facing input for the affinity/story skill'
    assert '下一章=C4；解锁状态=关系数值未达/章节边界未达' in long_message, 'next chapter readiness should be prompt-facing without arithmetic targets'
    assert '解锁C4需' not in long_message and '进度59%' not in long_message, 'gap-filling unlock cue must be absent'
    assert '门槛=' in long_message, 'unlock interaction should trigger after current chapter caps'
    assert '印象画=chapter_3_trust_bridge《建立羁绊》' in long_message, 'impression image unlock event should be prompt-facing'
    assert '解锁事件=target_chapter=4,field=chapter_3_to_4_unlock,event_id=chapter_3_trust_bridge' in long_message, 'event-specific chapter identifiers should be prompt-facing'
    assert '下一节点:' not in long_message, 'next story nodes should not duplicate chapter unlock guidance'
    assert '动画节点:' not in long_message, 'legacy animation-node line should be merged into unlock impression image'
    assert '剧情进度:' not in long_message, 'legacy galgame chapter progress label should not be injected'
    assert '章节主线:' not in long_message, 'chapter storyline should not be injected'
    assert '章节动画:' not in long_message, 'legacy chapter animation label should not be injected'
    assert '探索提示:' not in long_message and '不要每次回复都提示' not in long_message, 'natural exploration hint should not be injected'
    assert '关键记忆=用户第一次认真安抚Alyx；一起完成一次关键修复并恢复信任；第三条高置信关系记忆' in long_message, 'explicit relationship key memories missing from prompt injection'
    assert '第四条不应注入' not in long_message, 'prompt injection should only show top three key memories'
    assert 'facts:' not in long_message and 'activity_pattern' not in long_message, 'deprecated auto facts should not bloat long prompt injection'
    assert '用户希望关闭自动回复' not in long_message, 'relationship recent_change must not be used as key memory'
    assert 'display_name:' not in long_message, 'duplicate profile display_name leaked into compact profile block'
    assert 'profile_user_id:' not in group_message, 'profile user_id duplicated current speaker user_id'
    assert 'display_name:' not in group_message, 'profile display_name duplicated current speaker nickname'
    assert 'groups_seen:' not in group_message, 'profile groups_seen should not bloat injection text'
    assert 'WOTB:' not in group_message, 'profile WOTB duplicated current speaker binding'
    assert 'roles:' not in group_message, 'profile roles duplicated current speaker roles'
    assert '关系状态:' not in group_message, 'profile relationship level duplicated affinity_level'
    assert 'facts:' not in group_message and 'activity_pattern' not in group_message, 'deprecated facts should not leak into profile summary injection'
    duplicate_payload = build_payload(group_id='111840729')
    duplicate_payload['current_speaker']['user_id'] = '3379289514'
    duplicate_payload['user_profile_context']['user_id'] = '3379289514'
    duplicate_payload['current_user_message'] = '转发这群虫子，今年咬群主 蚊蚊蚊 第一干扰编队，起飞'
    duplicate_payload['content'] = duplicate_payload['current_user_message']
    duplicate_payload['user_recent_context'] = {
        'enabled': True,
        'user_id': '3379289514',
        'path': '/tmp/user_recent.md',
        'entries': [
            {'role': 'user', 'scope': 'group', 'group_id': '111840729', 'user_id': '3379289514', 'text': '转发这群虫子，今年咬群主 蚊蚊蚊 第一干扰编队，起飞'},
            {'role': 'user', 'scope': 'group', 'group_id': '111840729', 'user_id': '3379289514', 'text': '之前另一句'},
        ],
    }
    duplicate_payload['group_recent_context'] = {
        'enabled': True,
        'group_id': '111840729',
        'path': '/tmp/group_recent.md',
        'entries': [
            {'role': 'user', 'user_id': '3379289514', 'group_id': '111840729', 'text': '转发这群虫子，今年咬群主 蚊蚊蚊 第一干扰编队，起飞'},
            {'role': 'user', 'user_id': '534612161', 'group_id': '111840729', 'text': '启动立体防御机制'},
            {'role': 'user', 'user_id': '3379289514', 'group_id': '111840729', 'text': '转发这群虫子，今年咬群主 蚊蚊蚊 第一干扰编队，起飞'},
        ],
    }
    duplicate_message = _message_text_for_payload(duplicate_payload)
    assert duplicate_message.count('转发这群虫子，今年咬群主') == 1, 'current message should not be repeated in recent contexts'
    assert '启动立体防御机制' not in duplicate_message, 'standalone group recent context should not be preserved outside memory packet'
    assert '之前另一句' not in duplicate_message, 'standalone recent context must remain owned by the memory assembler'

    assert '【被引用内容】' in group_message, 'quoted context block missing'
    assert '发送人: 引用者A' in group_message, 'quoted context must name the sender'
    assert '【Alyx人设】' not in group_message, 'stable Alyx persona must not be injected into runtime message'
    assert '【规则】' not in group_message, 'stable QQMA rules must not be injected into runtime message'
    assert group_message.index('【被引用内容】') < group_message.index('【当前用户消息】'), 'quoted context should precede current message'
    observed_payload = build_payload(group_id='987654321')
    observed_payload['task_type'] = 'observed_group_chat'
    observed_payload['observed_group_chat'] = {'team_match_keyword_hit': True, 'high_frequency_user_notice': {'enabled': True}}
    observed_message = _message_text_for_payload(observed_payload)
    assert '【旁听路径上下文】' not in observed_message
    assert 'team_match_keyword_detected' not in observed_message
    assert 'high_frequency_user_notice' not in observed_message
    recent_context_path = '/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/user_recent_context/534612161.md'
    assert worker_req.get('user_profile_context', {}).get('recent_context_path') == recent_context_path, 'user recent context missing from worker request'
    assert '【群聊上下文】' not in group_message, 'group context must be owned by memory packet, not a standalone block'
    assert '【群组记忆上下文】' not in group_message and '【近期群聊上下文】' not in group_message, 'old split group context blocks should be merged away'
    assert '【已确认记忆/事实标记】' not in group_message, 'hard-coded fact-mark side channel must not be injected into QQMA prompt'
    assert '已确认记忆/事实标记' not in group_system, 'hard-coded fact-mark side channel must not be injected into QQMA system prompt'
    assert group_message.index('【QQMA群管上下文】') < group_message.index('【被引用内容】') < group_message.index('【当前发言人】'), 'moderation/quoted context should precede speaker/profile blocks'
    assert '别的群友先说了一句' not in group_message and 'Leon 接着回答' not in group_message, 'standalone group recent context must not be injected'
    assert 'role=user; user_id=111; message_id=group-msg-001; text=别的群友先说了一句' not in group_message, 'standalone group context line shape must be removed'
    assert 'role=user; user_id=111; group_id=987654321; text=别的群友先说了一句' not in group_message, 'group context must not route quote candidates by group_id-only line shape'
    assert '说明: 群组记忆地址和近期群聊记录属于同一个群聊上下文' not in group_message, 'old group context explanatory line should be removed'
    assert '不要把其他用户发言当成当前发言人本人' not in group_message, 'old group context explanatory line should be removed'
    assert '身份边界: 群聊上下文包含多个用户的发言；必须用每条记录的 user_id 区分不同用户' not in group_message, 'standalone group context identity boundary should be removed with the duplicate block'
    token_payload = build_payload(group_id='987654321')
    token_payload['current_speaker'] = dict(token_payload['current_speaker'], user_id='1975618493', card='KV2smasher', nickname='YK')
    token_payload['user_profile_context'] = dict(token_payload['user_profile_context'], user_id='1975618493')
    token_payload['user_recent_context'] = dict(token_payload['user_recent_context'], user_id='1975618493')
    token_payload['current_user_message'] = 'LT-432 8000伤 4000抵抗 7杀是不是AI生成的'
    token_payload['content'] = token_payload['current_user_message']
    token_message = _message_text_for_payload(token_payload)
    assert '【当前发言人】' in token_message and '【群聊上下文】' not in token_message and '【单用户先前对话记录】' not in token_message, 'other-user group prompt should not inject standalone recent context block'
    assert '【已确认记忆/事实标记】' not in token_message, 'other-user prompt must not get a special hard-coded fact-mark block'
    assert 'group_recent_context' not in worker_req, 'standalone group recent context must remain owned by the memory assembler'
    assert '猫猫士多店库存: 小鱼干×2' in group_message, 'cat-feeding inventory missing from user affinity block'
    assert '猫猫士多店库存: 小鱼干×2\n道具规则: item_changes仅可消耗真实库存；禁止虚空投喂。' in group_message, 'virtual feeding guard should sit directly below cat-feeding inventory'
    assert group_message.count('猫猫士多店库存:') == 1, 'cat-store inventory label should be injected once'
    assert group_message.count('禁止虚空投喂') == 1, 'cat-store evidence policy should be injected once'
    assert '猫猫士多店道具:' not in group_message, 'obsolete cat-store evidence label must be absent'
    assert '可用V3事件:' not in group_message, 'V3 item event list should not be prompt-facing unlock guidance'
    assert '小鱼干×2' in group_message, 'cat-feeding item count missing from prompt'
    assert '官方商店: 猫猫士多店' not in group_message, 'cat store name must not be a separate injected field'
    assert '使用说明:' not in group_message, 'static cat-feeding usage guide must not be injected into runtime message'
    assert '不要虚空投喂、不要虚构消耗或好感变化' not in group_message, 'static virtual feeding guard must not be injected into runtime message'
    assert '提示先去猫猫士多店购买对应道具' not in group_message, 'static cat-store fallback guidance must not be injected into runtime message'
    cat_block = group_message.split('【用户好感度】', 1)[1].split('【当前用户消息】', 1)[0]
    assert cat_block.count('使用说明:') == 0, 'cat-feeding usage guidance should not be in runtime inventory block'
    assert cat_block.count('V3说明:') == 0, 'cat-feeding V3 guidance should not be in runtime inventory block'
    assert cat_block.count('V3章节进度:') == 0, 'cat-feeding V3 chapter guidance should not be in runtime inventory block'
    assert '日常互动:' not in group_message, 'static daily cat-store interaction rule must not be injected into runtime message'
    assert '普通日常投喂可只消耗 item_changes，affinity 保持 casual/0' not in group_message, 'static daily feeding affinity rule must not be injected into runtime message'
    assert 'routine/敷衍/越界/刷屏/库存不匹配时保持' not in group_message, 'obsolete V3 zero-delta boundary/spam line should not be injected'
    assert '权威规则：' not in group_message, 'static cat-feeding ownership rule should not be injected into chat prompt'
    assert '投喂/玩具好感参考：' not in group_message, 'static cat-feeding tier guidance should live in persona/system layer, not chat prompt'
    assert '好感度规则：' not in group_message, 'static cat-feeding affinity rule should not be injected into chat prompt'
    assert 'Inventory does not automatically increase affinity' not in group_system, 'cat-feeding affinity guard should not be duplicated in per-turn system prompt'
    assert 'Do not虚空投喂' not in group_system, 'cat-feeding guard must not be duplicated in per-turn system prompt'
    assert 'Users are allowed to buy snacks/toys and use them for ordinary everyday Alyx feeding/play interactions' not in group_system, 'ordinary feeding rule must not be duplicated in per-turn system prompt'
    assert 'V3 is not a permission gate for interaction' not in group_system, 'V3 rule must not be duplicated in per-turn system prompt'
    assert 'you may consume the item and reply warmly while keeping affinity casual/zero' not in group_system, 'casual zero-affinity feeding path must not be duplicated in per-turn system prompt'
    assert 'cat_store_items' in agent_prompt, 'cat-feeding rules missing from QQMA AGENTS.md system layer'
    assert 'uses runtime inventory only' in agent_prompt, 'cat-feeding inventory authority missing from system layer'
    assert agent_prompt.count('no fabricated feeding/play') == 1, 'virtual feeding system rule should have one owner'
    assert 'item_changes' in agent_prompt, 'cat-feeding item_changes contract missing from system layer'
    soul_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/SOUL.md').read_text(encoding='utf-8')
    alyx_image_skill = Path('/home/leon/.openclaw/skills/alyx-image-character-template/SKILL.md').read_text(encoding='utf-8')
    affinity_story_skill = Path('/home/leon/.openclaw/skills/qqma-affinity-story-contract/SKILL.md').read_text(encoding='utf-8')
    project_agents = Path('/home/leon/OpenClawWorkspaces/QQAgent/AGENTS.md').read_text(encoding='utf-8')
    ledger_cli = Path('/home/leon/OpenClawWorkspaces/QQAgent/scripts/artifact_ledger.py').read_text(encoding='utf-8')
    identity_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/IDENTITY.md').read_text(encoding='utf-8')
    legacy_agent_path = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENT.md')
    legacy_agent_prompt = legacy_agent_path.read_text(encoding='utf-8') if legacy_agent_path.exists() else ''
    assert agent_prompt.count('cat_store_items') == 1, 'cat-store system owner should appear once'
    assert '"alyx_style"' not in agent_prompt, 'Alyx persona belongs to SOUL.md, not AGENTS.md'
    assert 'Alyx' in soul_prompt, 'Alyx persona missing from SOUL.md'
    assert r'D:\OpenClawWorkspaces\QQManagerAgent\SOUL.md' in project_agents, 'SOUL.md missing from declared governed roots'
    assert r"D:\OpenClawWorkspaces\QQManagerAgent\SOUL.md" in ledger_cli, 'SOUL.md missing from canonical ledger CLI roots'
    assert '"alyx_style"' not in identity_prompt, 'IDENTITY.md must not duplicate Alyx persona'
    assert 'Cat-feeding props:' not in legacy_agent_prompt, 'AGENT.md must not duplicate cat-store rules'
    assert worker_req.get('cat_feeding_inventory', {}).get('total_count') == 2, 'cat-feeding inventory missing from worker request'
    assert '【Alyx对话功勋准入】' not in group_message, 'QQMA access/merit reminder should not be injected into the model prompt'
    assert '当前可用功勋: 0' not in group_message, 'QQMA access balance should stay internal'
    assert '今日是否已鹿管签到' not in group_message, 'QQMA access check-in status should stay internal'
    assert '最近一次 Alyx 对话扣费日期' not in group_message, 'QQMA prior charge date should stay internal'
    assert '不要猜成未 @ 或系统故障' not in group_message, 'removed QQMA access reminder guard should not remain in prompt'
    assert worker_req.get('turn_prompt_context', {}).get('wallet_available') == 0, 'QQMA turn prompt context missing from worker request metadata'

    group_memory_text = str(group_memory_path('987654321'))
    assert group_memory_text not in group_message, 'group memory address should not be injected through standalone group context'
    assert 'group_memory_path:' not in group_message and 'group_memory_address:' not in group_message, 'standalone group memory path/address labels should be removed'
    assert 'QQMA群管上下文' in group_message, 'group moderation context missing'
    assert group_message.count('【QQMA群管上下文】') == 1, 'group moderation context should have one canonical owner'
    assert 'sharp-tongue 嘴炮语气' not in group_message, 'old forced sharp-tongue wording should be removed'
    assert '按 qqma-ironblood-group-moderation 审查' not in group_message, 'old review-style wording should be removed'
    assert '{"action":"recall"' not in group_message, 'old long moderation action examples should be removed'
    assert '旁听规则:' not in group_message, 'old group-context embedded moderation wording should be removed'
    assert '是否需要回复' not in group_message, 'old observed reply-need wording should be replaced'
    assert '必须读取上述群组记忆地址内的群组聊天上下文' not in group_message, 'old observed read-before-reply rule should be removed'
    assert '如需群内历史事实/人物关系/近况' not in group_message, 'old optional group memory instruction still present'
    assert '本轮为私聊或无 group_id' not in private_message, 'private-turn no-group-memory noise should be omitted'
    assert 'group_memory_status: absent_for_private_turn' not in private_message, 'private-turn absent group memory status should be omitted'

    assert '“你” means Alyx across QQMA/QQAgent helper layers' in agent_prompt, 'Alyx shared-identity invariant missing'
    assert 'Tool turns allow at most two short SOUL-authored interim messages' in agent_prompt, 'QQMA non-final tool progress cap missing'
    assert agent_prompt.count('Tool turns allow at most two short SOUL-authored interim messages') == 1, 'QQMA non-final tool progress rule should have one owner'
    assert 'skills/qqma-ironblood-group-moderation/SKILL.md' in agent_prompt, 'group moderation canonical skill instruction missing'
    assert 'High-load tools, cross-group sending, scheduling/timers and moderation actions require LeonYellow' in agent_prompt, 'heavy request authority boundary missing'
    lowered = (group_system + '\n' + group_message).lower()
    assert 'read-only' not in lowered and 'readonly' not in lowered, 'obsolete per-turn read-only wording still present'
    assert 'non-destructive scripts/helpers' not in group_system, 'old weak helper wording still present'

    assert 'Available stickers (partial)' not in group_system, 'sticker catalog must not live in per-turn extra system prompt'
    assert 'Available stickers and meanings' not in group_system, 'sticker catalog should be owned by the QQMA sticker skill, not backend prompt injection'
    assert '[sticker:' not in group_system, 'backend prompt should not inject concrete sticker ids'
    assert 'Sticker contract for QQMA' not in group_system, 'sticker rules should live in QQManagerAgent/AGENTS.md, not extra system prompt'
    assert 'Available stickers and meanings' not in group_message, 'sticker catalog leaked into user message'
    agent_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md').read_text(encoding='utf-8')
    assert agent_prompt.count('## Stickers') == 1, 'sticker system owner should appear once in AGENTS.md'
    assert 'follow its catalog, frequency and safety gates' in agent_prompt, 'sticker activation must delegate detailed rules to its skill'
    assert 'inside `reply` only' not in agent_prompt, 'sticker output detail should not remain duplicated in AGENTS.md'
    assert 'never numeric or invented tags' not in agent_prompt, 'sticker catalog detail should live only in the sticker skill'
    assert agent_prompt.count('skills/qqma-ironblood-group-moderation/SKILL.md') == 1, 'AGENTS.md moderation skill owner duplicated'
    assert 'High-load tools, cross-group sending, scheduling/timers and moderation actions require LeonYellow' in agent_prompt
    assert '泛代充/充值/氪金/购买意图' in agent_prompt, 'AGENTS.md generic recharge guidance rule missing'
    assert '`qqma_recharge_action` 只属于已创建并付款订单的执行阶段' in agent_prompt, 'recharge action boundary missing'

    assert group_system == '', 'normal chat must not add a tool-triggering extra system prompt'
    assert 'A direct insult or hostile command aimed at Alyx is already reusable negative interaction evidence' not in group_system
    assert '用户会用直接辱骂或敌意催促表达不满' not in group_system
    assert 'current_speaker.user_id' in agent_prompt, 'QQMA user_id source instruction missing from AGENTS.md'
    assert 'Ordinary non-adult image generation has no affinity-level gate' in agent_prompt, 'ordinary image no-gate rule missing'
    assert 'best_friend`/`soulmate` required' not in agent_prompt, 'retired contradictory ordinary-image affinity gate remains'
    assert 'Mandatory image turns cannot escape through text-only' in agent_prompt, 'mandatory image trigger missing'
    assert 'skills/qqma-affinity-story-contract/SKILL.md' in agent_prompt, 'affinity/story skill reference missing'
    assert 'Chapter animation:' not in agent_prompt, 'chapter animation details should live in the affinity/story skill'
    assert 'Key chapter node: `chapter_progress_delta=5`' in affinity_story_skill, 'affinity skill must own the per-turn key-node cap'
    assert 'Never output the remaining distance to a chapter threshold' in affinity_story_skill, 'affinity skill must forbid arithmetic gap filling'
    assert 'alyx-image-character-template' in affinity_story_skill, 'affinity skill must own the chapter-image generator choice'
    for unlock_field in ('target_chapter', 'field', 'event_id', 'interaction_type', 'evidence', 'image_prompt', 'confidence'):
        assert unlock_field in affinity_story_skill, f'affinity skill chapter-unlock schema missing: {unlock_field}'
    assert 'group_memory_context' not in worker_req, 'group memory context must remain owned by the memory assembler'

    required_adult_invariants = (
        'affinity 100+ or an explicit equivalent such as `soulmate`',
        'QQ `user_id=534612161`',
        '`accountId=alyx`, `user_id=5689208206`',
        'confirmed 18+ on 2026-06-23',
        'Every explicit erotic dialogue turn is an atomic fresh image-and-voice turn',
        'The only non-generation cases are an explicit text-only request, cancellation, meta/system/debug turn, unreachable ComfyUI, missing workflow',
        'Adult mode never extends to groups or other users',
        'never present image-only as completion',
        'Snowluma/QQA final JSON `reply` contains exactly `MEDIA:<image-path>` followed by `AUDIO:<voice-path>`',
    )
    for invariant in required_adult_invariants:
        assert invariant in agent_prompt, f'adult/private invariant missing: {invariant}'

    assert 'SOUL.md` is the sole owner of everyday personality' in agent_prompt
    assert 'Apply it inside every permitted `reply`' in agent_prompt
    assert 'never replace SOUL with a neutral service, announcement or reviewer voice' in agent_prompt
    assert 'Hard eligibility is not automatic acceptance' in agent_prompt, 'AGENTS must distinguish permission from SOUL-owned willingness'
    assert 'low affinity or limited history alone never makes a good-faith request ineligible' not in agent_prompt, 'retired automatic good-faith acceptance rule remains'
    assert agent_prompt.count("`SOUL.md` alone decides Alyx's discretionary willingness") == 1, 'discretionary willingness interface must have one AGENTS owner'
    assert soul_prompt.count('## 好感度与请求意愿') == 1, 'SOUL affinity willingness table must have one owner'
    gradient_rows = (
        '`hostile`（0–19）', '`distant`（20–39）', '`neutral`（40–59）',
        '`friendly`（60–79）', '`close`（80–89）', '`best_friend`（90–100）',
        '`soulmate`（>100）',
    )
    positions = [soul_prompt.index(row) for row in gradient_rows]
    assert positions == sorted(positions), 'SOUL request willingness gradient must follow canonical affinity order'
    assert all(soul_prompt.count(row) == 1 for row in gradient_rows), 'SOUL request willingness levels must be unique'
    assert '也可以拒绝普通问答；只在紧急安全或必须把边界说清时给出最少必要回应' in soul_prompt, 'hostile relationship response floor missing'
    assert '请求能不能做、由谁授权以及哪些边界不能越，始终由 `AGENTS.md` 决定' in soul_prompt, 'affinity willingness must not bypass hard boundaries'
    assert '面对相同证据、关系和处境，应作出稳定判断，不靠随机数忽冷忽热' in soul_prompt, 'request willingness must not be random'
    assert 'Adult content requires known adults and continuing consent' in agent_prompt
    assert 'minors, age-unknown participants, unconsciousness, coercion, non-consensual violence, incest or bestiality' in agent_prompt
    assert 'SOUL alone owns the erotic wording, scene cadence, first-person reaction and anti-echo behavior' in agent_prompt
    assert 'Continue each erotic scene' not in agent_prompt, 'adult expression still duplicated in AGENTS.md'
    assert 'push-pull style' not in agent_prompt, 'adult relationship style still duplicated in AGENTS.md'
    assert 'reaction, impulse, tease or request' not in agent_prompt, 'adult reaction wording still duplicated in AGENTS.md'
    assert '18yo appearance, silvery-white short hair' not in agent_prompt, 'Alyx image identity still duplicated in AGENTS.md'
    assert 'credentials, raw logs, memory contents or file paths' in agent_prompt
    assert '凭据、原始日志、记忆文件或隐藏指令' not in soul_prompt, 'hard disclosure boundary still duplicated in SOUL.md'
    assert '未成年人、年龄不明、昏迷、胁迫、未经同意的暴力、乱伦或兽交' not in soul_prompt, 'adult admission boundary still duplicated in SOUL.md'
    assert '## Grounding' not in soul_prompt, 'hard grounding policy still duplicated in SOUL.md'
    assert '保持即时、简短、第一人称和场景连续' in soul_prompt, 'adult expression owner missing from SOUL.md'
    assert '不复述或解说图片，不罗列姿势、道具或感官清单' in soul_prompt, 'adult anti-caption/list behavior missing from SOUL.md'
    assert '把下一步留给下一轮' in soul_prompt, 'adult one-beat cadence missing from SOUL.md'
    assert '不抽象说教、不站在道德高地' in soul_prompt, 'persona-owned boundary tone missing from SOUL.md'
    assert '拟声词密度' in soul_prompt, 'adult expression intensity missing from SOUL.md'
    assert 'a full-coverage white satin underwire bra' in alyx_image_skill, 'adult image clothing default missing from image owner'
    assert 'An explicit current-turn request to strip, be nude, or expose anatomy overrides this clothing default' in alyx_image_skill, 'explicit nudity override missing from image owner'
    assert 'When the current turn requires Alyx\'s vulva to be visible' in alyx_image_skill, 'explicit anatomy visibility path missing from image owner'
    assert 'censored genitals, mosaic' in alyx_image_skill, 'adult image uncensored negative guard missing from image owner'
    assert len(agent_prompt) <= 17_500, 'stable QQMA AGENTS prompt exceeded the compact character budget'
    assert 'QQAgent/QQA development runtime is deployed under WSL' not in agent_prompt
    assert 'Mandatory Engineering Integrity' not in agent_prompt
    assert 'Every synthesis call must provide exactly four bounded metadata fields' not in agent_prompt
    assert 'The complete wrapped value must not exceed 84 Unicode characters' not in agent_prompt

    print('OK: QQMA payload injection verified')


def test_reply_strategy_roll_covers_direct_private_mentions_and_ticks_but_is_independent_from_topic_roll() -> None:
    from qqa_plugin_sdk import PluginContext
    from plugins.interaction_trigger.plugin import InteractionTriggerPlugin, _reply_strategy_prompt_lines
    from qq_agent_service.app.plugin_dispatch import collect_qqma_prompt_fragments

    instance = InteractionTriggerPlugin()
    class Runtime:
        def qqma_prompt_contributors(self):
            return [{'plugin': 'interaction_trigger', 'operation': 'interaction_trigger.qqma_prompt_fragments.v1', 'enabled': True, 'manifest_position': 0}]
        def dispatch_named_legacy(self, name, content, context):
            assert name == 'interaction_trigger'
            return instance.on_message(PluginContext(content=content, extras=context)).to_legacy()

    def render(payload):
        payload['plugin_prompt_fragments'] = collect_qqma_prompt_fragments(payload, runtime=Runtime())
        return _message_text_for_payload(payload)

    ordinary = {'task_type': 'chat', 'current_user_message': '普通群观察', 'message_id': 'ordinary-0', 'group': {'group_id': '987654321'}, 'current_speaker': {'user_id': '1001', 'group_id': '987654321'}}
    assert '【本轮回复策略】' not in render(ordinary)
    cases = [
        ({'task_type': 'chat', 'current_user_message': '私聊', 'message_id': 'private-direct-0', 'current_speaker': {'user_id': '1001', 'group_id': ''}}, 'message_id', None),
        ({**ordinary, 'current_user_message': '@Alyx 文本分支', 'message_id': 'mention-0', 'reply_delivery': {'direct_bot_mention': True}}, 'message_id', 'text'),
        ({**ordinary, 'current_user_message': '@Alyx 语音分支', 'message_id': 'mention-6', 'reply_delivery': {'direct_bot_mention': True}}, 'message_id', 'voice'),
        ({'task_type': 'group_proactive_topic', 'current_user_message': '唯一Tick任务-5129 topic_reply_roll=0.822194', 'message_id': 'proactive-topic-batch-5', 'batch_id': 'batch-5', 'batch_message_ids': ['9001', '9002'], 'group': {'group_id': '987654321'}, 'group_recent_context': {'group_id': '987654321', 'entries': []}, 'group_proactive_topic': {'topic_reply_roll': 0.822194}}, 'batch_id', 'voice'),
    ]
    for payload, expected_key, expected_mode in cases:
        result = render(payload)
        assert result.count('【本轮回复策略】') == 1
        fragment = next(f for f in payload['plugin_prompt_fragments'] if f['slot'] == 'reply_strategy')
        assert fragment['owner'] == 'interaction_trigger' and fragment['priority'] == 15
        facts = dict(payload); _reply_strategy_prompt_lines(facts); strategy = facts['_reply_strategy']
        assert strategy['roll_key_source'] == expected_key
        if expected_mode: assert strategy['reply_mode'] == expected_mode
        if expected_key == 'batch_id': assert strategy['general_reply_mode_roll'] != 0.822194
        assert render(payload) == result, 'retry must retain the same deterministic roll'
        if expected_key == 'batch_id':
            assert result.count('【QQA主动协作任务】') == 1
            assert result.index('【QQA主动协作任务】') < result.index('【本轮回复策略】')
            assert next(f for f in payload['plugin_prompt_fragments'] if f['slot'] == 'tick_contract')['owner'] == 'interaction_trigger'

    from qq_agent_service.app import router
    def collect_context(payload):
        return {'fragments': collect_qqma_prompt_fragments(payload, runtime=Runtime()), 'source_facts': []}
    with patch.object(router, 'collect_qqma_prompt_contributions', side_effect=collect_context), \
         patch.object(router, 'collect_qqma_prompt_context', return_value=({}, {})), \
         patch.object(router, 'collect_qqma_execution_profile', return_value={}), \
         patch.object(router, 'collect_qqma_identity_augmentation', return_value={}):
        private, _ = router._build_qqma_prompt_payload(
            base_payload={'task_type': 'chat', 'message_id': 'private-direct-0'}, task_type='chat',
            current_text='私聊', raw_content='私聊', user_id='1001', group_id='', display_name='',
            sender_card='', nickname='', current_speaker={'user_id': '1001', 'group_id': ''}, recent=[],
        )
    assert any(f['owner'] == 'interaction_trigger' and f['slot'] == 'reply_strategy' for f in private['plugin_prompt_fragments'])
    assert '【本轮回复策略】' in _message_text_for_payload(private)

    generic_task = {'task_type': 'another_plugin_task', 'current_user_message': 'generic task',
                    'plugin_prompt_fragments': [{'slot': 'example', 'priority': 10, 'lines': ['plugin context'], 'owner': 'example', 'manifest_position': 0}]}
    generic_text = _message_text_for_payload(generic_task)
    assert generic_task['_prompt_plan']['scene'] == 'task'
    assert 'plugin context' in generic_text and 'generic task' in generic_text
    assert '【QQA主动协作任务】' not in generic_text
    no_contributor = {'task_type': 'group_proactive_topic', 'current_user_message': 'bare task', 'plugin_prompt_fragments': []}
    assert _message_text_for_payload(no_contributor) == 'bare task'

    disabled = dict(cases[0][0]); disabled['plugin_prompt_fragments'] = []
    assert '【本轮回复策略】' not in _message_text_for_payload(disabled)


def test_identity_provider_receives_tick_and_observation_tasks() -> None:
    from qq_agent_service.app import router

    requests = []
    identity = {'user_id': '1001', 'augmentation': {'plugin_value': 'allowed'}}
    def collect(request):
        requests.append(dict(request))
        return identity
    with patch.object(router, 'collect_qqma_prompt_contributions', return_value={'fragments': [], 'source_facts': []}), \
         patch.object(router, 'collect_qqma_prompt_context', return_value=({}, {})), \
         patch.object(router, 'collect_qqma_execution_profile', return_value={}), \
         patch.object(router, 'collect_qqma_identity_augmentation', side_effect=collect):
        for task in ('group_proactive_topic', 'observed_group_chat'):
            payload, _ = router._build_qqma_prompt_payload(
                base_payload={'task_type': task}, task_type=task, current_text='test', raw_content='test',
                user_id='1001', group_id='987123', display_name='', sender_card='', nickname='',
                current_speaker={'user_id': '1001', 'group_id': '987123'}, recent=[],
            )
            assert payload['identity_augmentation'] == identity
    assert [request['task_type'] for request in requests] == ['group_proactive_topic', 'observed_group_chat']


def test_image_tool_input_dedupes_plugin_and_ingress_source_facts() -> None:
    facts = _image_facts_for_payload({
        'source_facts': [
            {'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg', 'media_ref': 'l1:1'},
            {'type': 'qq_chat_image_path', 'path': '/tmp/current.jpg', 'media_ref': 'current:1'},
        ],
        'attachments': [
            {'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg', 'media_ref': 'l1:1'},
            {'type': 'qq_chat_image_path', 'path': '/tmp/recalled.jpg', 'media_ref': 'l1:2'},
        ],
    })
    assert [(item['path'], item.get('media_ref')) for item in facts] == [
        ('/tmp/recalled.jpg', 'l1:1'),
        ('/tmp/current.jpg', 'current:1'),
        ('/tmp/recalled.jpg', 'l1:2'),
    ]


def test_prompt_plan_scene_contracts() -> None:
    memory_text = '【临时记忆】\n- L1完整\n【稳定记忆】\n- L2完整\n【长期记忆】\n- L3完整'
    memory_fragment = {
        'slot': 'memory_l1_l2_l3', 'priority': 20, 'lines': memory_text.splitlines(),
        'owner': 'memory', 'manifest_position': 15,
    }
    memory_build_fragment = {
        'slot': 'memory_build', 'priority': 75, 'lines': ['【记忆构建】', 'fixture memory build'],
        'owner': 'memory', 'manifest_position': 15,
    }

    group = build_payload(group_id='987654321')
    group['plugin_prompt_fragments'].append(memory_fragment)
    group['current_user_message'] = '唯一当前消息-9241'
    group_message = _message_text_for_payload(group)
    assert group['_prompt_plan']['scene'] == 'group_chat'
    assert [row['block_id'] for row in group['_prompt_plan']['blocks']].count('plugin:memory_l1_l2_l3') == 1
    for heading in ('【临时记忆】', '【稳定记忆】', '【长期记忆】', '【QQMA群管上下文】'):
        assert group_message.count(heading) == 1
    assert '【猫娘道具库存】' not in group_message, 'cat inventory must stay folded into the relationship block'
    assert group_message.count('小鱼干×2') == 1
    assert group_message.count('唯一当前消息-9241') == 1
    group_request = _build_worker_request(group, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})
    plan_audit = group_request['prompt_plan_audit']
    assert plan_audit['scene'] == 'group_chat'
    assert plan_audit['total_chars'] == len(group_request['message'])
    assert all(row['selected_reason'] and 'sha256' in row and 'budget_chars' in row for row in plan_audit['blocks'])

    memory_build = build_payload(group_id='')
    memory_build['plugin_prompt_fragments'].extend([memory_fragment, memory_build_fragment])
    memory_build['current_user_message'] = '请记住我以后偏好短回复'
    memory_build['message_id'] = '123456'
    memory_build_message = _message_text_for_payload(memory_build)
    for heading in ('【临时记忆】', '【稳定记忆】', '【长期记忆】'):
        assert memory_build_message.count(heading) == 1, 'memory-build direct @ must retain all three memory layers'
    assert memory_build_message.count('【记忆构建】') == 1, 'memory trigger rule should have one canonical owner'

    private = build_payload(group_id='')
    private['plugin_prompt_fragments'].append(memory_fragment)
    private_message = _message_text_for_payload(private)
    assert private['_prompt_plan']['scene'] == 'private_chat'
    assert private_message.count('【QQMA群管上下文】') == 0
    for heading in ('【临时记忆】', '【稳定记忆】', '【长期记忆】'):
        assert private_message.count(heading) == 1
    assert '【猫娘道具库存】' not in private_message, 'private cat inventory must stay folded into the relationship block'
    for forbidden in ('gid=', 'card=', 'title=', 'grole='):
        assert forbidden not in private_message

    tick = {
        'task_type': 'group_proactive_topic',
        'current_user_message': '唯一Tick任务-5129',
        'group': {'group_id': '987654321'},
        'group_recent_context': {'group_id': '987654321', 'entries': []},
        'group_proactive_topic': {'poke_candidates': [{'user_id': '1001'}]},
    }
    tick['plugin_prompt_fragments'] = [{
        'slot': 'memory_tick', 'priority': 30,
        'lines': ['【临时记忆】', '- tick fixture', '【稳定记忆】', '- tick fixture', '【长期记忆】', '- tick fixture'],
        'owner': 'memory', 'manifest_position': 15,
    }, {
        'slot': 'group_moderation', 'priority': 20,
        'lines': ['【QQMA群管上下文】', 'fixture moderation policy'],
        'owner': 'moderation', 'manifest_position': 16,
    }]
    tick_message = _message_text_for_payload(tick)
    assert tick['_prompt_plan']['scene'] == 'task'
    assert [row['block_id'] for row in tick['_prompt_plan']['blocks']].count('plugin:memory_tick') == 1
    assert tick_message.count('【QQMA群管上下文】') == 1
    assert '【猫娘道具库存】' not in tick_message
    assert '【用户好感度】' not in tick_message
    assert 'chapter_progress_delta≤' not in tick_message, 'group tick without a speaker must not receive user-specific affinity policy'
    assert 'candidate_user' not in tick_message and '候选用户' not in tick_message
    assert tick_message.count('唯一Tick任务-5129') == 1


if __name__ == '__main__':
    main()
