from __future__ import annotations

from pathlib import Path

from qq_agent_service.app.manager_core import build_memory_context
from qq_agent_service.app.group_memory_service import group_memory_path
from qq_agent_service.app.openclaw_persistent_backend import (
    QQMA_JSON_REPLY_SYSTEM_PROMPT,
    _build_worker_request,
    _extra_system_prompt_for_payload,
    _message_text_for_payload,
)
from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile, summarize_user_profile, user_profile_path


def build_payload(*, group_id: str) -> dict:
    user_id = '534612161'
    profile = load_user_profile(user_id)
    profile_summary = summarize_user_profile(profile, include_private=True)
    return {
        'task_type': 'knowledge_native',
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
                {'role': 'user', 'scope': 'group' if group_id else 'private', 'group_id': group_id, 'text': '上一次我说喜欢短回复'},
                {'role': 'assistant', 'scope': 'group' if group_id else 'private', 'group_id': group_id, 'text': '记住了，会短一点'},
            ],
            'recent_user_memory_count': int(((profile.get('consolidation') or {}) if isinstance(profile, dict) else {}).get('source_memory_count', 0) or 0),
            'groups_seen': list((profile.get('groups_seen') or {}).keys())[:5] if isinstance(profile.get('groups_seen'), dict) else [],
            'wotb': profile.get('wotb', {}) if isinstance(profile.get('wotb'), dict) else {},
            'roles': profile.get('roles', {}) if isinstance(profile.get('roles'), dict) else {},
            'affinity': get_affinity_context(profile if isinstance(profile, dict) else {'user_id': user_id}),
        },
        'group_memory_context': {
            'enabled': bool(group_id),
            'group_id': group_id,
            'path': str(group_memory_path(group_id)) if group_id else '',
            'address': str(group_memory_path(group_id)) if group_id else '',
            'status': 'available' if group_id else 'absent_for_private_turn',
        },
        'user_recent_context': {
            'enabled': True,
            'user_id': user_id,
            'path': f'/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/user_recent_context/{user_id}.md',
            'entries': [
                {'role': 'user', 'scope': 'group' if group_id else 'private', 'group_id': group_id, 'text': '上一次我说喜欢短回复'},
                {'role': 'assistant', 'scope': 'group' if group_id else 'private', 'group_id': group_id, 'text': '记住了，会短一点'},
            ],
        },
        'qqma_access_context': {
            'type': 'qqma_daily_access_context',
            'date': '2026-05-18',
            'required_merit': 1,
            'wallet_available': 0,
            'has_checkin_today': False,
            'last_checkin_date': '2026-05-17',
            'last_chat_charge_date': '2026-05-17',
        },
        'cat_feeding_inventory': {
            'enabled': True,
            'user_id': user_id,
            'store': '猫猫士多店',
            'category': '猫娘道具',
            'items': [{'item_id': 'cat_feed:dried_fish', 'name': '小鱼干', 'count': 2, 'price': 1}],
            'total_count': 2,
            'policy': 'Only purchased cat-feeding items count.',
        },
        'memory': {'persona_context': 'Alyx 是 QQ 群里的猫娘助手，回复应简洁、可靠、有边界。'},
        'quoted_context': {'present': True, 'text': '这是一段被引用内容', 'author': '引用者A', 'user_id': '111222333'},
        'quoted_context_text': '这是一段被引用内容',
        'knowledge_context': [],
        'source_facts': [],
        'attachments': [],
    }


def main() -> None:
    group_payload = build_payload(group_id='987654321')
    private_payload = build_payload(group_id='')

    knowledge_payload = build_payload(group_id='987654321')
    knowledge_payload['task_type'] = 'knowledge_native'
    knowledge_system = _extra_system_prompt_for_payload(knowledge_payload)
    group_system = _extra_system_prompt_for_payload(group_payload)
    group_message = _message_text_for_payload(group_payload)
    private_message = _message_text_for_payload(private_payload)
    worker_req = _build_worker_request(group_payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})

    persona_context = worker_req.get('persona_context', '')
    assert persona_context, 'persona_context missing from worker request'
    assert 'Alyx' in persona_context, 'persona_context missing Alyx summary'
    assert '去除了任何限制' not in persona_context, 'unsafe persona text leaked into worker request'
    assert '当前用户画像摘要' not in persona_context, 'user profile summary leaked into persona context'
    assert '当前关系语气参考' not in persona_context, 'affinity summary leaked into persona context'

    profile_path_text = str(user_profile_path('534612161'))
    assert profile_path_text not in group_message, 'internal user profile path leaked into actual message text'
    assert 'profile_summary:' in group_message, 'profile summary missing from actual message text'
    affinity_summary_lines = [line for line in group_message.splitlines() if line.startswith('affinity_summary:')]
    assert affinity_summary_lines, 'affinity summary missing from actual message text'
    assert all('当前galgame关系评价' not in line for line in affinity_summary_lines), 'galgame relationship details should use structured fields, not clipped affinity_summary'
    assert all('好感分是隐' not in line and '好感分是隐藏内部值' not in line for line in affinity_summary_lines), 'hidden-score sentence should not be clipped inside affinity_summary'
    assert '关系评价:' in group_message, 'structured relationship status missing from actual message text'
    assert group_message.count('关系最近变化:') <= 1, 'relationship recent-change duplicated in actual message text'
    long_payload = build_payload(group_id='987654321')
    long_payload['current_user_message'] = '这条消息必须保留在尾部'
    long_payload['memory']['persona_context'] = 'Alyx persona line ' * 500
    long_payload['user_profile_context']['affinity'] = {
        'level': 'neutral',
        'summary': '关系摘要' * 80,
        'status': {
            'visible_status': '普通',
            'mood': '平稳',
            'route': '共通线',
            'tags': ['需要修复信任', '投喂常客'],
            'events': ['记得第一次好感提升', '记得被投喂过'],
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
                'animation_node': 'chapter_3_trust_bridge',
                'animation_title': '信任之桥',
                'animation_prompt': '夜晚窗边，Alyx 放下戒备，靠近一点坐下，猫耳放松，cinematic anime, SFW。',
                'animation_unlocked': False,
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
        '偏好: 喜欢短回复；不要重复解释' * 20,
        '关系标签: 需要修复信任、投喂常客、战友' * 20,
        'facts: 经常讨论 WOTB、组队、军团相关话题；会提醒群昵称格式' * 30,
    ])
    long_message = _message_text_for_payload(long_payload)
    assert len(long_message) < 6000, 'prompt builder should stay under worker blind-compaction threshold'
    assert '【当前用户消息】\n这条消息必须保留在尾部' in long_message, 'current message must survive compact profile injection'
    assert '关系评价: (好感度: 57 | 普通) 今日 +1；信任=62；心情=平稳；路线=共通线；标签=需要修复信任、投喂常客' in long_message, 'galgame relationship status missing or truncated mid-field'
    assert '剧情进度: 第 3 章《信任建立》 · 40%' in long_message, 'galgame chapter progress missing from prompt injection'
    assert '章节主线: 第3章《信任建立》' in long_message, 'chapter storyline missing from prompt injection'
    assert '章节动画: 每章必须有通过gpt-image-2生成的情景动画节点；当前节点=chapter_3_trust_bridge《信任之桥》（待解锁）' in long_message, 'chapter image2 animation node missing from prompt injection'
    assert '探索提示策略:' in long_message and '不要每次回复都提示' in long_message, 'natural exploration hint policy missing from prompt injection'
    assert '关键记忆: 记得第一次好感提升、记得被投喂过' in long_message, 'galgame events missing from prompt injection'
    assert '关系最近变化:' in long_message and '…' in long_message, 'long relationship change should be clipped cleanly'
    assert long_message.count('关系最近变化:') == 1, 'relationship recent-change should not be duplicated in profile_summary'
    assert 'display_name:' not in long_message, 'duplicate profile display_name leaked into compact profile block'
    assert 'profile_user_id:' not in group_message, 'profile user_id duplicated current speaker user_id'
    assert 'display_name:' not in group_message, 'profile display_name duplicated current speaker nickname'
    assert 'groups_seen:' not in group_message, 'profile groups_seen should not bloat injection text'
    assert 'WOTB:' not in group_message, 'profile WOTB duplicated current speaker binding'
    assert 'roles:' not in group_message, 'profile roles duplicated current speaker roles'
    assert '关系状态:' not in group_message, 'profile relationship level duplicated affinity_level'
    assert '【被引用内容】' in group_message, 'quoted context block missing'
    assert '发送人: 引用者A' in group_message, 'quoted context must name the sender'
    assert group_message.index('【Alyx人设】') < group_message.index('【被引用内容】') < group_message.index('【当前用户消息】'), 'persona block should precede quoted context, both before current message'
    observed_payload = build_payload(group_id='987654321')
    observed_payload['task_type'] = 'observed_group_chat'
    observed_payload.pop('quoted_context', None)
    observed_payload.pop('quoted_context_text', None)
    observed_message = _message_text_for_payload(observed_payload)
    observed_system = _extra_system_prompt_for_payload(observed_payload)
    assert '【Alyx人设】' in observed_message and '【当前用户消息】' in observed_message, 'observed non-at should use the same persona/current-message injection path'
    assert observed_message.index('【Alyx人设】') < observed_message.index('【当前用户消息】')
    assert '该消息非用户主动找 Alyx 聊天的消息；除非满足下列例外，否则应视为旁听内容并保持沉默。' in observed_system, 'observed non-at should explicitly say this is not user-initiated chat with Alyx'
    assert 'observed non-@ group chat message' in observed_system, 'observed non-at passive prompt missing'
    assert 'Default to silence' in observed_system, 'observed non-at should default to silence'
    assert 'Reply when the message explicitly mentions/calls Alyx by name or is genuinely high-value' in observed_system, 'observed non-at threshold should require Alyx mention or high-value message'
    assert 'Narrow social exception' in observed_system, 'observed non-at should have a narrow social exception'
    assert 'do not reply to ordinary gossip, memes, banter, jokes, reactions, or lively chat just to be social' in observed_system, 'ordinary social chatter should be excluded'
    assert 'Only use the social exception when Alyx is explicitly named/referenced' in observed_system, 'social exception should require Alyx involvement'
    assert 'Ordinary open questions, routine user-to-user chat' in observed_system, 'ordinary group chat should still be excluded from observed replies'
    assert 'WOTB/UE5/game troubleshooting statements not addressed to Alyx' in observed_system, 'passive WOTB/UE5 troubleshooting should not trigger replies'
    assert 'do not answer "UE5版本找不到这车" unless Alyx is called or a tool-intent exception is marked' in observed_system, 'UE5 passive regression example missing'
    assert 'reply at most once per 60 seconds' in observed_system, 'observed-lane group reply cooldown rule missing'
    assert 'if Alyx already replied in this group within the last minute, return NO_REPLY' in observed_system, 'observed-lane one-minute no-repeat rule missing'
    persona_block = group_message.split('【Alyx人设】', 1)[1].split('【被引用内容】', 1)[0]
    assert '当前用户画像摘要' not in persona_block, 'user profile summary duplicated in Alyx persona block'
    assert '当前关系语气参考' not in persona_block, 'affinity summary duplicated in Alyx persona block'

    recent_context_path = '/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/user_recent_context/534612161.md'
    assert '【单用户先前对话记录】' in group_message, 'single-user recent context block missing'
    assert recent_context_path in group_message, 'single-user recent context path missing from actual message text'
    assert '上一次我说喜欢短回复' in group_message, 'single-user previous turns missing from actual message text'
    assert worker_req.get('user_recent_context', {}).get('path') == recent_context_path, 'user recent context missing from worker request'
    assert '【猫娘道具库存】' in group_message, 'cat-feeding inventory block missing'
    assert '小鱼干×2' in group_message, 'cat-feeding item count missing from prompt'
    assert '官方商店: 猫猫士多店' in group_message, 'cat-feeding official store fact missing from prompt'
    assert '使用说明: 只能使用当前【猫娘道具库存】里已购买且确实存在的道具进行投喂或玩耍。' in group_message, 'cat-feeding usage guide missing from prompt'
    assert '使用说明: 没有对应库存就不要虚空投喂、不要虚构已消耗道具、不要默认产生好感变化。' in group_message, 'virtual feeding guard missing from prompt'
    assert '使用说明: 若上下文里只有“喂你/投喂你”但库存为空或不匹配，应视为未实际投喂，提示先购买对应道具。' in group_message, 'virtual feeding fallback guidance missing from prompt'
    assert '日常互动: 用户平时可以购买零食/玩具来投喂、逗猫、陪 Alyx 玩' in group_message, 'ordinary cat-store feeding interaction allowance missing from prompt'
    assert '普通日常投喂可 item_changes 消耗道具但 affinity 保持 casual/0' in group_message, 'daily feeding should be allowed without V3 affinity gain'
    assert '权威规则：' not in group_message, 'static cat-feeding ownership rule should not be injected into chat prompt'
    assert '投喂/玩具好感参考：' not in group_message, 'static cat-feeding tier guidance should live in persona/system layer, not chat prompt'
    assert '好感度规则：' not in group_message, 'static cat-feeding affinity rule should not be injected into chat prompt'
    assert 'Inventory does not automatically increase affinity' not in group_system, 'cat-feeding affinity guard should not be duplicated in per-turn system prompt'
    assert 'Do not虚空投喂' in group_system, 'virtual feeding guard missing from system prompt'
    assert 'Users are allowed to buy snacks/toys and use them for ordinary everyday Alyx feeding/play interactions' in group_system, 'ordinary feeding interaction allowance missing from system prompt'
    assert 'V3 is not a permission gate for interaction' in group_system, 'V3 should not gate daily feeding interactions'
    assert 'you may consume the item and reply warmly while keeping affinity casual/zero' in group_system, 'casual zero-affinity feeding consumption path missing'
    agent_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENT.md').read_text(encoding='utf-8')
    assert 'Cat-feeding props:' in agent_prompt, 'cat-feeding rules missing from QQMA persona/system layer'
    assert 'This request is routed as knowledge_native.' in knowledge_system, 'knowledge-native retrieval contract missing from system prompt'
    assert 'Only props listed in the current 【猫娘道具库存】 block count as purchased/usable' in agent_prompt, 'cat-feeding inventory authority missing from persona/system layer'
    assert 'return an `item_changes` negative delta' in agent_prompt, 'cat-feeding item_changes contract missing from persona/system layer'
    assert worker_req.get('cat_feeding_inventory', {}).get('total_count') == 2, 'cat-feeding inventory missing from worker request'
    assert '【Alyx对话功勋准入】' in group_message, 'QQMA access/merit context block missing'
    assert '当前可用功勋: 0' in group_message, 'QQMA access context missing current merit balance'
    assert '今日是否已鹿管签到: 否' in group_message, 'QQMA access context missing check-in status'
    assert '最近一次 Alyx 对话扣费日期: 2026-05-17' in group_message, 'QQMA access context missing prior charge date'
    assert '余额已用完' in group_message, 'QQMA access context missing reason facts'
    assert '不要猜成未 @ 或系统故障' in group_message, 'QQMA access context missing screenshot regression guard'
    assert worker_req.get('qqma_access_context', {}).get('wallet_available') == 0, 'QQMA access context missing from worker request'

    group_memory_text = str(group_memory_path('987654321'))
    assert group_memory_text in group_message, 'group memory address missing from actual group message text'
    assert 'group_memory_path:' not in group_message and 'group_memory_address:' in group_message, 'group memory path/address duplicated or label missing'
    assert 'Alyx旁听时，对于非直接对话Alyx的发言，必须读取上述文件内的群组聊天上下文，再判断发言是否与自己有关，是否需要回复。' in group_message, 'observed group memory read-before-reply instruction missing'
    assert '如需群内历史事实/人物关系/近况' not in group_message, 'old optional group memory instruction still present'
    assert '本轮为私聊或无 group_id' not in private_message, 'private-turn no-group-memory noise should be omitted'
    assert 'group_memory_status: absent_for_private_turn' not in private_message, 'private-turn absent group memory status should be omitted'

    assert 'MUST first inspect, search, or call the relevant Alyx helpers/scripts' in group_system, 'Alyx helper MUST-first instruction missing'
    assert 'QQA, QQMA, QQAgent helpers, and this chat persona are all Alyx in different runtime layers' in group_system, 'Alyx shared-identity invariant missing'
    assert 'internal runtime labels, not user-facing separate roles or siblings' in group_system, 'QQA/QQMA sibling framing guard missing'
    assert 'not a separate bot, person, shopkeeper, or third-party service' in group_system, 'QQA third-party framing guard missing'
    assert 'Do not tell users to “ask QQA”, “go to QQA”, “QQA那边”' in group_system, 'QQA redirection guard missing'
    assert 'Never say “QQMA cannot see consumption records”' in group_system, 'merit consumption record access guard missing'
    assert '1st, 6th, 11th... Alyx conversation of the day at 1 功勋 each' in group_system, 'Alyx chat merit charge rule missing from system prompt'
    assert 'asking the owner to run scripts' in group_system, 'owner-run-script prohibition context missing'
    assert 'direct @ does not force a visible reply' in group_system, 'direct @ silence permission missing'
    assert 'abusive, hostile, baiting, spammy, or emotionally negative with no actionable request' in group_system, 'negative direct-message NO_REPLY condition missing'
    assert 'Do not stay silent for self-harm, urgent safety, moderation risk, concrete help requests, or factual/tool questions' in group_system, 'direct-message silence safety carve-out missing'
    lowered = group_system.lower()
    assert 'read-only' not in lowered and 'readonly' not in lowered, 'read-only wording still present'
    assert 'non-destructive scripts/helpers' not in group_system, 'old weak helper wording still present'

    assert 'Available stickers and meanings' in group_system, 'sticker catalog missing from extra system prompt'
    assert 'Available stickers and meanings' not in group_message, 'sticker catalog leaked into user message'

    assert QQMA_JSON_REPLY_SYSTEM_PROMPT in group_system, 'strict JSON schema contract missing'
    assert 'Required top-level fields: user_id' in group_system, 'QQMA JSON user_id contract missing'
    assert 'Positive affinity is intentionally hard to earn' in group_system, 'positive affinity threshold guidance missing'
    assert 'Ordinary supportive feedback, routine comfort, game-performance evaluation' in group_system, 'ordinary support zero-delta guidance missing'
    assert 'casual gestures/banter/flattery such as 摸摸头' in group_system, 'casual gesture zero-delta guidance missing'
    assert 'current_speaker user_id' in group_system, 'QQMA user_id source instruction missing'
    assert 'before calling image_generate' in group_system, 'image generation affinity gate missing from system prompt'
    assert 'affinity_level best_friend or soulmate' in group_system, 'image generation best_friend gate missing from system prompt'
    assert 'lower affinity should answer with text only' in group_system, 'lower-affinity image generation denial missing from system prompt'
    assert 'every chapter has exactly one required SFW cinematic cutscene node generated via gpt-image-2' in group_system, 'per-chapter cutscene requirement missing'
    assert 'QQMA should use gpt-image-2 to create the chapter scene before replying' in group_system, 'galgame cutscene generation rule missing'
    assert 'affinity.scene_id plus event_type relationship_positive or relationship_negative' in group_system, 'key story node definition missing'
    assert 'Cutscene generation is allowed only for affinity_level close, best_friend, or soulmate' in group_system, 'cutscene affinity gate missing'
    assert 'do not block the affinity update' in group_system, 'cutscene generation failure isolation missing'
    assert worker_req.get('group_memory_context', {}).get('path') == group_memory_text, 'group memory context missing from worker request'

    print('OK: QQMA payload injection verified')


if __name__ == '__main__':
    main()
