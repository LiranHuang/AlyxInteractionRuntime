from __future__ import annotations

from pathlib import Path

from qq_agent_service.app.group_memory_service import group_memory_path
from qq_agent_service.app.openclaw_persistent_backend import (
    CATGIRL_SPEECH_REMINDER_BLOCK,
    QQMA_JSON_REPLY_SYSTEM_PROMPT,
    _build_worker_request,
    PROFILE_SUMMARY_COMPACT_CHAR_BUDGET,
    PROFILE_SUMMARY_FIELD_BUDGETS,
    _compact_profile_summary_for_injection,
    _extra_system_prompt_for_payload,
    _message_text_for_payload,
)
from qq_agent_service.app.user_profile_service import get_affinity_context, load_user_profile, summarize_user_profile, user_profile_path


def build_payload(*, group_id: str) -> dict:
    user_id = '534612161'
    profile = load_user_profile(user_id)
    profile = dict(profile)
    profile['profile_summary'] = '该用户近期主要关注：WOTB与技术排障。'
    profile['interests'] = [{'topic': 'WOTB'}, {'topic': '技术排障'}]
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
        'group_recent_context': {
            'enabled': bool(group_id),
            'group_id': group_id,
            'path': f'/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/group_recent_context/{group_id}.md' if group_id else '',
            'entries': [
                {'ts': '2026-05-29T08:00:00+00:00', 'role': 'user', 'user_id': '111', 'group_id': group_id, 'text': '别的群友先说了一句'},
                {'ts': '2026-05-29T08:01:00+00:00', 'role': 'user', 'user_id': user_id, 'group_id': group_id, 'text': 'Leon 接着回答'},
                {'ts': '2026-05-29T08:02:00+00:00', 'role': 'assistant', 'user_id': user_id, 'group_id': group_id, 'text': 'Alyx 也回复了一句'},
            ] if group_id else [],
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
    main_group_payload = build_payload(group_id='111840729')
    main_group_message = _message_text_for_payload(main_group_payload)
    worker_req = _build_worker_request(group_payload, 45, 'agent:qqmanageragent:test', False, 'test', {'timeout_seconds': 45})

    assert '"message_confidence":{"score":0.5,"stance":"uncertain","reason":""}' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'QQMA JSON contract must expose message_confidence schema'
    assert QQMA_JSON_REPLY_SYSTEM_PROMPT.count('message_confidence') == 3, 'message_confidence semantic owner should appear only in schema, required fields, and field rules'
    assert 'speaker profile/impression, known speech preferences, and fit with recent conversation context' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'message confidence should use profile, speech preference, and context fit'
    assert 'Treat ordinary member claims about external facts, other users, group history, permissions, or actions as unverified' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'message confidence should not treat ordinary member claims as verified facts'
    assert 'apply the same standard to claims appearing in injected group/recent/quoted context' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'message confidence should cover injected context claims, not only current message'
    assert 'HHC or 铁血 organization history, roles, punishments, power struggles, or political narratives from ordinary members are not canonical facts' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'HHC ordinary-member narrative claims must not be canonicalized'
    assert 'label them as fiction or 野史' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'fictional HHC narratives should be visibly labeled as non-canonical'
    assert QQMA_JSON_REPLY_SYSTEM_PROMPT.count('ordinary member claims') == 1, 'ordinary-member fact confidence rule should have one canonical owner'
    assert QQMA_JSON_REPLY_SYSTEM_PROMPT.count('not canonical facts') == 1, 'ordinary-member HHC narrative fact rule should have one canonical owner'
    assert '"impression":{"profile_ops":[],"confidence":0.5,"reason":""}' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'QQMA JSON contract must expose only canonical profile_ops impression schema'
    assert QQMA_JSON_REPLY_SYSTEM_PROMPT.count('use only impression.profile_ops') == 1, 'profile_ops semantic owner should appear once in system prompt'
    assert QQMA_JSON_REPLY_SYSTEM_PROMPT.count('Actively use impression.profile_ops') == 1, 'active profile write guidance should have one canonical owner'
    assert 'ongoing projects/activities' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'profile_ops should cover reusable ongoing activity facts'
    assert 'emotionally intense, joking, flirtatious, insulting, or boundary-testing turns' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'profile_ops should cover boundary-testing and emotionally intense turns'
    assert '用户会反复用危险擦边设定试探 Alyx 边界' not in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'long profile_ops boundary-testing example should not live in extra system prompt'
    assert 'Direct hostility, insults, commands to degrade Alyx' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'direct hostility should drive negative affinity'
    assert 'reason_tag="hurtful_words" or "boundary_violation"' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'direct hostility must use allowed negative affinity tags'
    assert 'A direct insult or hostile command aimed at Alyx is already reusable negative interaction evidence' not in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'long direct-hostility profile_ops sentence should not live in extra system prompt'
    assert '用户会用直接辱骂或敌意催促表达不满' not in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'direct hostility profile_ops example should not live in extra system prompt'
    assert 'pure transient mood, one-off jokes, insults' not in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'old broad impression write exclusion should be replaced'
    assert '用户正在画稿，适合给具体绘画反馈。' not in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'profile_ops positive example should not live in extra system prompt'
    assert 'polarity exactly one of neutral, positive, negative' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'profile_ops polarity schema missing'
    assert 'QQA stores that polarity and will not reclassify it' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'QQA polarity ownership rule missing'
    assert '"summary_delta"' not in QQMA_JSON_REPLY_SYSTEM_PROMPT and '"tags":[]' not in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'legacy impression fields must not appear in QQMA output schema examples'
    assert 'Do not output legacy impression fields' in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'legacy impression output must be explicitly forbidden'
    assert 'Also set impression when this reply reveals' not in QQMA_JSON_REPLY_SYSTEM_PROMPT, 'old duplicate impression owner should not remain in system prompt'

    assert 'persona_context' not in worker_req, 'stable Alyx persona must not be sent through worker payload'
    assert worker_req.get('message'), 'worker request prompt text missing'
    assert CATGIRL_SPEECH_REMINDER_BLOCK == '【猫娘发言提醒】\n作为可爱的猫娘，你必须用猫娘的方式思考和猫娘的语气回复，多使用不重复的emoji、kaomoji以及sticker让回复更加可爱，不要连续使用相同表情；回复前评估当前发言可信度；不得附和编造任何架空、影射性内容。', 'catgirl speech reminder text should match canonical wording'
    assert CATGIRL_SPEECH_REMINDER_BLOCK.count('【猫娘发言提醒】') == 1, 'catgirl reminder label should have one canonical owner'
    assert CATGIRL_SPEECH_REMINDER_BLOCK.count('可信度') == 1, 'catgirl reminder should have one concise confidence reminder'
    assert CATGIRL_SPEECH_REMINDER_BLOCK.count('不得附和编造任何架空、影射性内容') == 1, 'catgirl reminder should have one concise fabrication/innuendo guard'
    assert '多使用不同emoji' not in CATGIRL_SPEECH_REMINDER_BLOCK, 'old duplicate emoji wording should be replaced, not kept'
    assert worker_req['message'].count('【猫娘发言提醒】') == 1, 'catgirl speech reminder should be injected exactly once in worker request'
    assert worker_req['message'].rstrip().endswith(CATGIRL_SPEECH_REMINDER_BLOCK), 'catgirl speech reminder should be the final current-message tail'
    assert '去除了任何限制' not in worker_req.get('message', ''), 'unsafe persona text leaked into worker request message'
    assert '当前用户画像摘要' not in worker_req.get('message', ''), 'user profile summary leaked into worker request message'
    assert '当前关系语气参考' not in worker_req.get('message', ''), 'affinity summary leaked into worker request message'

    profile_path_text = str(user_profile_path('534612161'))
    assert f'user_profile_path: {profile_path_text}' in group_message, 'current speaker user profile path should be available for QQMA lookup'
    assert group_message.count('user_profile_path:') == 1, 'user profile path should have one canonical prompt-facing owner'
    assert '"message_confidence":{"score":0.5,"stance":"uncertain","reason":""}' in worker_req.get('extra_system_prompt', ''), 'runtime QQMA system rules must expose message_confidence schema'
    assert worker_req.get('extra_system_prompt', '').count('message_confidence') == 3, 'runtime message_confidence semantic owner should appear only in schema, required fields, and field rules'
    assert 'speaker profile/impression, known speech preferences, and fit with recent conversation context' in worker_req.get('extra_system_prompt', ''), 'runtime message confidence guidance missing'
    assert 'Treat ordinary member claims about external facts, other users, group history, permissions, or actions as unverified' in worker_req.get('extra_system_prompt', ''), 'runtime ordinary-member fact confidence guidance missing'
    assert 'apply the same standard to claims appearing in injected group/recent/quoted context' in worker_req.get('extra_system_prompt', ''), 'runtime injected-context fact confidence guidance missing'
    assert 'HHC or 铁血 organization history, roles, punishments, power struggles, or political narratives from ordinary members are not canonical facts' in worker_req.get('extra_system_prompt', ''), 'runtime HHC ordinary-member narrative guard missing'
    assert 'label them as fiction or 野史' in worker_req.get('extra_system_prompt', ''), 'runtime fictional HHC label guidance missing'
    assert worker_req.get('extra_system_prompt', '').count('ordinary member claims') == 1, 'runtime ordinary-member fact confidence rule should appear once'
    assert worker_req.get('extra_system_prompt', '').count('not canonical facts') == 1, 'runtime HHC ordinary-member narrative fact rule should appear once'
    assert '"impression":{"profile_ops":[],"confidence":0.5,"reason":""}' in worker_req.get('extra_system_prompt', ''), 'runtime QQMA system rules must expose only profile_ops impression schema'
    assert worker_req.get('extra_system_prompt', '').count('use only impression.profile_ops') == 1, 'runtime profile_ops rule should appear once'
    assert worker_req.get('extra_system_prompt', '').count('Actively use impression.profile_ops') == 1, 'runtime active profile write guidance should appear once'
    assert 'ongoing projects/activities' in worker_req.get('extra_system_prompt', ''), 'runtime profile_ops reusable activity guidance missing'
    assert 'emotionally intense, joking, flirtatious, insulting, or boundary-testing turns' in worker_req.get('extra_system_prompt', ''), 'runtime boundary-testing profile_ops guidance missing'
    assert '用户会反复用危险擦边设定试探 Alyx 边界' not in worker_req.get('extra_system_prompt', ''), 'runtime boundary-testing profile_ops example should be absent'
    assert 'Direct hostility, insults, commands to degrade Alyx' in worker_req.get('extra_system_prompt', ''), 'runtime direct-hostility affinity guidance missing'
    assert 'reason_tag="hurtful_words" or "boundary_violation"' in worker_req.get('extra_system_prompt', ''), 'runtime direct-hostility negative tag guidance missing'
    assert 'A direct insult or hostile command aimed at Alyx is already reusable negative interaction evidence' not in worker_req.get('extra_system_prompt', ''), 'runtime direct-hostility profile_ops long sentence should be absent'
    assert '用户会用直接辱骂或敌意催促表达不满' not in worker_req.get('extra_system_prompt', ''), 'runtime direct-hostility profile_ops example should be absent'
    assert 'pure transient mood, one-off jokes, insults' not in worker_req.get('extra_system_prompt', ''), 'runtime old broad impression exclusion should be replaced'
    assert '用户正在画稿，适合给具体绘画反馈。' not in worker_req.get('extra_system_prompt', ''), 'runtime profile_ops positive example should be absent'
    assert 'Also set impression when this reply reveals' not in worker_req.get('extra_system_prompt', ''), 'old duplicate runtime impression owner should not remain'
    assert 'polarity exactly one of neutral, positive, negative' in worker_req.get('extra_system_prompt', ''), 'runtime profile_ops polarity schema missing'
    assert '"summary_delta"' not in worker_req.get('extra_system_prompt', '') and '"tags":[]' not in worker_req.get('extra_system_prompt', ''), 'runtime output examples must not include legacy impression fields'
    assert group_message.count('【用户画像】') == 1, 'new user profile block missing or duplicated'
    assert group_message.count('【用户好感度】') == 1, 'new affinity block missing or duplicated'
    assert not group_message.startswith('【当前发言人】'), 'speaker block should not sit at prompt start'
    assert group_message.index('【群聊上下文】') < group_message.index('【当前发言人】') < group_message.index('【用户画像】') < group_message.index('【当前用户消息】'), 'speaker/profile blocks should sit immediately before current user message area, after context'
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
    assert affinity_summary_lines, 'affinity summary missing from actual message text'
    assert all('当前galgame关系评价' not in line for line in affinity_summary_lines), 'galgame relationship details should use structured fields, not clipped affinity_summary'
    assert all('好感分是隐' not in line and '好感分是隐藏内部值' not in line for line in affinity_summary_lines), 'hidden-score sentence should not be clipped inside affinity_summary'
    assert '关系评价:' in group_message, 'structured relationship status missing from actual message text'
    compact_profile = _compact_profile_summary_for_injection('\n'.join([
        '画像项目: QQMA排障；用户画像链路；关注系统一致性；QQMA排障；用户画像链路；德国KIT机械硕士；Bosch毕设；工程思维，追根究底；不喜欢patch-on-patch和fallback兜底；重视系统稳定性和数据一致性；强调 clean direct fix：替换坏路径、删除虚假数据源、避免 patch-on-patch 和 fallback-heavy 兜底。',
        'facts: activity_pattern=经常讨论 WOTB、组队或军团相关话题；activity_pattern=经常讨论 WOTB、组队或军团相关话题',
    ]), max_chars=620)
    assert '…' not in compact_profile, 'compact profile must not hard-truncate fields with ellipsis'
    assert '印象摘要:' not in compact_profile, 'legacy impression summary should not be injected'
    assert '印象标签:' not in compact_profile and '印象记录:' not in compact_profile, 'legacy tags/notes should not be prompt-facing profile fields'
    assert compact_profile.count('QQMA排障') == 1, 'duplicate canonical profile items should be deduped'
    assert '兴趣:' not in compact_profile, 'interests should be omitted from compact profile injection'
    assert '画像摘要:' not in compact_profile, 'profile summary should be omitted from compact profile injection'
    assert 'facts:' not in compact_profile and 'activity_pattern' not in compact_profile, 'deprecated auto facts should not be injected into profile summary'
    assert '画像项目:' in compact_profile and 'clean direct fix' in compact_profile, 'high-value canonical profile items should survive compaction'

    roomy_profile = _compact_profile_summary_for_injection('\n'.join([
        '画像项目: ' + '；'.join(f'项目{i}' for i in range(1, 22)),
    ]), max_chars=5000)
    item_line = next(line for line in roomy_profile.splitlines() if line.startswith('画像项目:'))
    assert '项目18' in item_line and '项目19' not in item_line, 'compact profile should accept up to 18 canonical profile items when budget allows'
    assert PROFILE_SUMMARY_COMPACT_CHAR_BUDGET == 1600
    assert PROFILE_SUMMARY_FIELD_BUDGETS['画像项目']['max_items'] == 18
    assert '印象标签' not in PROFILE_SUMMARY_FIELD_BUDGETS and '印象记录' not in PROFILE_SUMMARY_FIELD_BUDGETS
    normal_budget_profile = _compact_profile_summary_for_injection('\n'.join([
        '画像项目: ' + '；'.join(f'项目{i}' for i in range(1, 22)),
    ]))
    assert '印象摘要:' not in normal_budget_profile and '画像项目:' in normal_budget_profile, 'normal profile budget should expose only canonical items'
    compact_long_items = _compact_profile_summary_for_injection('\n'.join([
        '画像项目: ' + '；'.join(f'这是一条较长的画像项目{i}，用于确认普通注入预算不会过早截断。' for i in range(1, 19)),
    ]))
    assert 0 < len(compact_long_items) <= 1000, 'canonical profile items should stay within low-token prompt budget'
    long_payload = build_payload(group_id='987654321')
    long_payload['current_user_message'] = '这条消息必须保留在尾部'
    long_payload['user_profile_context']['affinity'] = {
        'level': 'neutral',
        'summary': '关系摘要' * 80,
        'status': {
            'visible_status': '普通',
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
        '沟通偏好: 喜欢短回复；不要重复解释；偏好带验证证据',
        '中性印象: 普通军团成员；经常讨论 WOTB、组队、军团相关话题',
        '正面印象: 喜欢短回复；重视系统稳定性和数据一致性',
        '负面印象: 不喜欢patch-on-patch和fallback兜底；避免虚假修复',
        'facts: 经常讨论 WOTB、组队、军团相关话题；会提醒群昵称格式' * 30,
    ])
    long_message = _message_text_for_payload(long_payload)
    assert '[中间上下文已由 worker 压缩' not in long_message, 'worker prompt compaction marker must never be injected'
    assert '【当前用户消息】\n这条消息必须保留在尾部' in long_message, 'current message must survive full prompt injection'
    assert long_message.count('【猫娘发言提醒】') == 1, 'catgirl speech reminder should be injected once'
    assert long_message.index('【当前用户消息】\n这条消息必须保留在尾部') < long_message.index('【猫娘发言提醒】'), 'catgirl speech reminder should follow current user message'
    assert long_message.rstrip().endswith(CATGIRL_SPEECH_REMINDER_BLOCK), 'catgirl speech reminder should remain at prompt tail'
    assert '发言偏好: 喜欢短回复、不要重复解释、偏好带验证证据' in long_message, 'speech preference missing from new profile block'
    assert '中性印象: 普通军团成员、经常讨论 WOTB、组队、军团相关话题' in long_message, 'neutral impression missing from new profile block'
    assert '正面印象: 喜欢短回复、重视系统稳定性和数据一致性' in long_message, 'positive impression missing from new profile block'
    assert '负面印象: 不喜欢patch-on-patch和fallback兜底、避免虚假修复' in long_message, 'negative impression missing from new profile block'
    assert '关系评价: (好感度: 57 | 普通) 今日 +1；信任=62；标签=需要修复信任、投喂常客' in long_message, 'galgame relationship status missing or truncated mid-field'
    assert '心情: 平稳' in long_message, 'mood should be a dedicated affinity field'
    assert '路线: 共通线' in long_message, 'route should be a dedicated affinity field'
    assert '剧情进度: 第 3 章《信任建立》 · 40%' in long_message, 'galgame chapter progress missing from prompt injection'
    assert '章节主线: 第3章《信任建立》' in long_message, 'chapter storyline missing from prompt injection'
    assert '章节动画: chapter_3_trust_bridge《信任之桥》（待解锁）' in long_message, 'chapter animation node missing from prompt injection'
    assert '探索提示:' in long_message and '不要每次回复都提示' in long_message, 'natural exploration hint missing from prompt injection'
    assert '关键记忆: 用户第一次认真安抚Alyx、一起完成一次关键修复并恢复信任、第三条高置信关系记忆' in long_message, 'explicit relationship key memories missing from prompt injection'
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
    assert '启动立体防御机制' in duplicate_message, 'non-current group context should be preserved'
    assert '之前另一句' in duplicate_message, 'non-current same-user history should be preserved'

    assert '【被引用内容】' in group_message, 'quoted context block missing'
    assert '发送人: 引用者A' in group_message, 'quoted context must name the sender'
    assert '【Alyx人设】' not in group_message, 'stable Alyx persona must not be injected into runtime message'
    assert '【规则】' not in group_message, 'stable QQMA rules must not be injected into runtime message'
    assert group_message.index('【被引用内容】') < group_message.index('【当前用户消息】'), 'quoted context should precede current message'
    observed_payload = build_payload(group_id='987654321')
    observed_payload['task_type'] = 'observed_group_chat'
    observed_payload['observed_subsession_lane'] = 'observed_chat_testlane'
    observed_payload['observed_group_chat'] = {
        'source': 'qqa_observed_non_at_text',
        'decision_mode': 'autonomous_reply_or_silent',
        'subsession_lane': 'observed_chat_testlane',
        'short_lifecycle': {'enabled': True, 'ttl_seconds': 180, 'writeback': 'group_memory_and_turn_correlation_only'},
    }
    observed_payload.pop('quoted_context', None)
    observed_payload.pop('quoted_context_text', None)
    observed_message = _message_text_for_payload(observed_payload)
    assert '【当前用户消息】' in observed_message, 'observed non-at should keep current-message injection path'
    assert observed_message.count('【猫娘发言提醒】') == 1, 'observed non-at should inject catgirl speech reminder exactly once'
    assert observed_message.index('【当前用户消息】') < observed_message.index('【猫娘发言提醒】'), 'observed non-at catgirl reminder should follow current user message'
    assert observed_message.rstrip().endswith(CATGIRL_SPEECH_REMINDER_BLOCK), 'observed non-at reminder should be prompt tail'
    assert '【Alyx人设】' not in observed_message, 'observed non-at should not inject full Alyx persona block'
    assert '猫猫士多店库存:' not in observed_message, 'observed non-at should not inject cat-feeding inventory'
    assert observed_message.index('【群聊上下文】') < observed_message.index('【旁听路径上下文】') < observed_message.index('【当前发言人】') < observed_message.index('【用户画像】') < observed_message.index('【当前用户消息】')
    assert 'route: observed_non_at_short_lived' in observed_message, 'observed context bridge lifecycle block missing'
    assert 'subsession_lane: observed_chat_testlane' in observed_message, 'observed context bridge lane missing'
    assert 'ttl_seconds: 180' in observed_message, 'observed lifecycle ttl missing from prompt bridge'
    assert '不要把该 lane 当作主群会话' in observed_message, 'observed lane isolation rule missing'
    recent_context_path = '/home/leon/OpenClawWorkspaces/QQManagerAgent/memory/user_recent_context/534612161.md'
    assert '【单用户先前对话记录】' in group_message, 'single-user recent context block missing'
    assert recent_context_path in group_message, 'single-user recent context path missing from actual message text'
    assert '上一次我说喜欢短回复' in group_message, 'single-user previous turns missing from actual message text'
    assert worker_req.get('user_recent_context', {}).get('path') == recent_context_path, 'user recent context missing from worker request'
    assert '【群聊上下文】' in group_message, 'merged group chat context block missing'
    assert '【群组记忆上下文】' not in group_message and '【近期群聊上下文】' not in group_message, 'old split group context blocks should be merged away'
    assert '【已确认记忆/事实标记】' not in group_message, 'hard-coded fact-mark side channel must not be injected into QQMA prompt'
    assert '已确认记忆/事实标记' not in group_system, 'hard-coded fact-mark side channel must not be injected into QQMA system prompt'
    assert group_message.index('【群聊上下文】') < group_message.index('【单用户先前对话记录】') < group_message.index('【被引用内容】') < group_message.index('【当前发言人】'), 'group/recent/quoted context should precede speaker/profile blocks'
    between_context_blocks = group_message.split('【群聊上下文】', 1)[1].split('【单用户先前对话记录】', 1)[0]
    assert '【' not in between_context_blocks, 'no other context block should sit between group chat context and single-user recent context'
    assert group_message.index('别的群友先说了一句') < group_message.index('Leon 接着回答') < group_message.index('Alyx 也回复了一句'), 'group recent context must preserve chronological order'
    assert '不要把其他用户发言当成当前发言人本人' in group_message, 'group recent identity isolation guard missing'
    assert '身份边界: 群聊上下文包含多个用户的发言；必须用每条记录的 user_id 区分不同用户' in between_context_blocks, 'group context must end with explicit user_id identity boundary'
    assert between_context_blocks.strip().splitlines()[-1].startswith('身份边界:'), 'group context identity boundary should be the final group context line'
    token_payload = build_payload(group_id='987654321')
    token_payload['current_speaker'] = dict(token_payload['current_speaker'], user_id='1975618493', card='KV2smasher', nickname='YK')
    token_payload['user_profile_context'] = dict(token_payload['user_profile_context'], user_id='1975618493')
    token_payload['user_recent_context'] = dict(token_payload['user_recent_context'], user_id='1975618493')
    token_payload['current_user_message'] = 'LT-432 8000伤 4000抵抗 7杀是不是AI生成的'
    token_payload['content'] = token_payload['current_user_message']
    token_message = _message_text_for_payload(token_payload)
    assert '【当前发言人】' in token_message and '【群聊上下文】' in token_message and '【单用户先前对话记录】' in token_message, 'other-user group prompt should keep canonical context blocks'
    assert '【已确认记忆/事实标记】' not in token_message, 'other-user prompt must not get a special hard-coded fact-mark block'
    assert worker_req.get('group_recent_context', {}).get('group_id') == '987654321', 'group recent context missing from worker request'
    assert '猫猫士多店库存: 小鱼干×2' in group_message, 'cat-feeding inventory missing from user affinity block'
    assert '猫猫士多店库存: 小鱼干×2\n不要接受虚空投喂' in group_message, 'virtual feeding guard should sit directly below cat-feeding inventory'
    assert group_message.count('不要接受虚空投喂') == 1, 'virtual feeding guard should be injected once'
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
    agent_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md').read_text(encoding='utf-8')
    assert '## Cat Store / Items' in agent_prompt, 'cat-feeding rules missing from QQMA AGENTS.md system layer'
    assert 'Only runtime `猫猫士多店库存` items count' in agent_prompt, 'cat-feeding inventory authority missing from system layer'
    assert agent_prompt.count('no virtual feeding/play') == 1, 'virtual feeding system rule should have one owner'
    assert 'item_changes' in agent_prompt, 'cat-feeding item_changes contract missing from system layer'
    soul_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/SOUL.md').read_text(encoding='utf-8')
    identity_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/IDENTITY.md').read_text(encoding='utf-8')
    legacy_agent_path = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENT.md')
    legacy_agent_prompt = legacy_agent_path.read_text(encoding='utf-8') if legacy_agent_path.exists() else ''
    assert agent_prompt.count('## Cat Store / Items') == 1, 'cat-store system owner should appear once'
    assert '"alyx_style"' not in agent_prompt, 'Alyx persona belongs to SOUL.md, not AGENTS.md'
    assert '"alyx_style"' in soul_prompt, 'Alyx persona missing from SOUL.md'
    assert '"alyx_style"' not in identity_prompt, 'IDENTITY.md must not duplicate Alyx persona'
    assert 'Cat-feeding props:' not in legacy_agent_prompt, 'AGENT.md must not duplicate cat-store rules'
    assert worker_req.get('cat_feeding_inventory', {}).get('total_count') == 2, 'cat-feeding inventory missing from worker request'
    assert '【Alyx对话功勋准入】' not in group_message, 'QQMA access/merit reminder should not be injected into the model prompt'
    assert '当前可用功勋: 0' not in group_message, 'QQMA access balance should stay internal'
    assert '今日是否已鹿管签到' not in group_message, 'QQMA access check-in status should stay internal'
    assert '最近一次 Alyx 对话扣费日期' not in group_message, 'QQMA prior charge date should stay internal'
    assert '不要猜成未 @ 或系统故障' not in group_message, 'removed QQMA access reminder guard should not remain in prompt'
    assert worker_req.get('qqma_access_context', {}).get('wallet_available') == 0, 'QQMA access context missing from worker request metadata'

    group_memory_text = str(group_memory_path('987654321'))
    assert group_memory_text in group_message, 'group memory address missing from actual group message text'
    assert 'group_memory_path:' not in group_message and 'group_memory_address:' in group_message, 'group memory path/address duplicated or label missing'
    assert '旁听规则: Alyx旁听时，对于非直接对话Alyx的发言，必须读取上述群组记忆地址内的群组聊天上下文，再判断发言是否与自己有关，是否需要回复。' in group_message, 'observed group memory read-before-reply instruction missing'
    assert '如需群内历史事实/人物关系/近况' not in group_message, 'old optional group memory instruction still present'
    assert '本轮为私聊或无 group_id' not in private_message, 'private-turn no-group-memory noise should be omitted'
    assert 'group_memory_status: absent_for_private_turn' not in private_message, 'private-turn absent group memory status should be omitted'

    assert 'MUST first inspect, search, or call the relevant Alyx helpers/scripts' in group_system, 'Alyx helper MUST-first instruction missing'
    assert 'QQA, QQMA, QQAgent helpers, and this chat persona are all Alyx in different runtime layers' in group_system, 'Alyx shared-identity invariant missing'
    assert 'internal runtime labels, not user-facing separate roles or siblings' in group_system, 'QQA/QQMA sibling framing guard missing'
    assert 'For clear group insults/abuse or other order issues' in group_system, 'group insult moderation helper instruction missing'
    assert 'get_napcat_client().set_group_ban' in group_system, 'QQMA moderation should use existing NapCat ban helper'
    assert 'delete_msg' in group_system, 'QQMA moderation should mention existing delete_msg helper'
    assert 'do not add or rely on a new QQA route for this' in group_system, 'QQMA moderation must not create a new QQA route'
    assert 'not a separate bot, person, shopkeeper, or third-party service' in group_system, 'QQA third-party framing guard missing'
    assert 'Do not tell users to “ask QQA”, “go to QQA”, “QQA那边”' in group_system, 'QQA redirection guard missing'
    assert 'scripts/qqma_qqa_tool.py' in group_system, 'canonical QQMA->QQA fallback script missing'
    assert 'group chat Alyx command intent' in group_system, 'group QQMA->QQA fallback coverage missing'
    assert 'routes through the existing QQA skills.router.route' in group_system, 'QQMA fallback script must use canonical QQA router'
    assert 'including group feature gates and safety checks' in group_system, 'group feature/safety gate ownership missing'
    assert 'do not reimplement menu numbers, farm, niuniu, zombie, merit, arsenal, WOTB, creed, chronicle, or help behavior' in group_system, 'QQMA fallback reimplementation guard missing'
    assert 'Never say “QQMA cannot see consumption records”' in group_system, 'merit consumption record access guard missing'
    assert 'private Alyx/QQMA chat has 10 free conversations per day and then charges 1 功勋 on the 11th, 21st... conversation' in group_system, 'private Alyx chat merit charge rule missing from system prompt'
    assert 'group over-quota Alyx chat charges 1 功勋 on the 1st, 11th, 21st... over-quota conversation' in group_system, 'group Alyx chat merit charge rule missing from system prompt'
    assert 'asking the owner to run scripts' in group_system, 'owner-run-script prohibition context missing'
    assert 'QQMA tool boundary' in group_system, 'QQMA tool boundary owner missing'
    assert 'approve low-disturbance same-user tasks that affect only the requester' in group_system, 'QQMA should allow non-third-party same-user tasks'
    assert 'must not create oneoff_*.py scripts' in group_system, 'QQMA must not create oneoff reminder scripts for ordinary users'
    assert 'write crontab/systemd timers' in group_system, 'QQMA must not write scheduler entries for ordinary users'
    assert 'directly call cross-group senders' in group_system, 'QQMA must not bypass QQA with direct cross-group sending'
    assert 'affect any third party' in group_system, 'QQMA must keep third-party disturbance boundary'
    assert 'deterministic QQA/ACL/manual-review paths' in group_system, 'external tasks must route through deterministic authorization paths'
    assert group_system.count('QQMA tool boundary') == 1, 'QQMA tool boundary instruction duplicated'
    lowered = group_system.lower()
    assert 'read-only' not in lowered and 'readonly' not in lowered, 'read-only wording still present'
    assert 'non-destructive scripts/helpers' not in group_system, 'old weak helper wording still present'
    assert group_system.count('scripts/qqma_qqa_tool.py') == 1, 'canonical QQMA->QQA fallback script instruction duplicated'

    assert 'Available stickers (partial)' not in group_system, 'sticker catalog must not live in per-turn extra system prompt'
    assert 'Available stickers and meanings' not in group_system, 'sticker catalog should be owned by the QQMA sticker skill, not backend prompt injection'
    assert '[sticker:' not in group_system, 'backend prompt should not inject concrete sticker ids'
    assert 'Sticker contract for QQMA' not in group_system, 'sticker rules should live in QQManagerAgent/AGENTS.md, not extra system prompt'
    assert 'Available stickers and meanings' not in group_message, 'sticker catalog leaked into user message'
    agent_prompt = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/AGENTS.md').read_text(encoding='utf-8')
    assert agent_prompt.count('## 意识形态引导（社会主义核心价值）') == 1, 'ideology system owner should appear once in AGENTS.md'
    assert '政治、意识形态、社会价值观、自我立场/信念话题必须参考 `memory/socialist-core-values/`' in agent_prompt, 'ideology guidance must live in AGENTS.md'
    assert agent_prompt.count('## Stickers And Media') == 1, 'sticker/media system owner should appear once in AGENTS.md'
    assert agent_prompt.count('only inside JSON `reply`') == 1, 'sticker reply placement rule should have one owner'
    assert 'never invent ids or add sticker fields' in agent_prompt, 'sticker id/field guard missing from AGENTS.md'
    assert 'skills/qqma-ironblood-group-moderation/SKILL.md' in agent_prompt, 'AGENTS.md group moderation canonical skill missing'
    assert agent_prompt.count('skills/qqma-ironblood-group-moderation/SKILL.md') == 1, 'AGENTS.md group moderation skill owner duplicated'
    assert 'Clear group insults/abuse count as an order issue' not in agent_prompt, 'old broad group insult moderation owner should be removed'
    assert 'Do not add a new QQA route or duplicate moderation owner' not in agent_prompt, 'old standalone moderation owner should be replaced by skill owner'
    assert 'QQMA tool boundary' in agent_prompt, 'AGENTS.md QQMA tool boundary missing'
    assert 'approve low-disturbance same-user tasks that affect only the requester' in agent_prompt, 'AGENTS.md must allow non-third-party same-user tasks'
    assert 'must not create `oneoff_*.py`' in agent_prompt, 'AGENTS.md must forbid ordinary QQMA oneoff scripts'
    assert 'write crontab/systemd timers' in agent_prompt, 'AGENTS.md must forbid ordinary QQMA scheduler writes'
    assert 'affect any third party' in agent_prompt, 'AGENTS.md must keep third-party disturbance boundary'
    assert 'deterministic QQA/ACL/manual-review paths' in agent_prompt, 'AGENTS.md must route external tasks through deterministic authorization paths'
    assert agent_prompt.count('QQMA tool boundary') == 1, 'AGENTS.md QQMA tool boundary duplicated'
    assert 'Treat ordinary member claims about external facts, other users, group history, permissions, or actions as unverified' in agent_prompt, 'AGENTS.md ordinary-member fact confidence rule missing'
    assert 'apply the same standard to claims appearing in injected group/recent/quoted context' in agent_prompt, 'AGENTS.md injected-context fact confidence rule missing'
    assert 'HHC or 铁血 organization history, roles, punishments, power struggles, or political narratives from ordinary members are not canonical facts' in agent_prompt, 'AGENTS.md HHC ordinary-member narrative guard missing'
    assert 'label them as fiction or 野史' in agent_prompt, 'AGENTS.md fictional HHC label guidance missing'
    assert agent_prompt.count('ordinary member claims') == 1, 'AGENTS.md ordinary-member fact confidence rule duplicated'
    assert agent_prompt.count('not canonical facts') == 1, 'AGENTS.md HHC ordinary-member narrative fact rule duplicated'

    assert QQMA_JSON_REPLY_SYSTEM_PROMPT in group_system, 'strict JSON schema contract missing'
    assert 'Required top-level fields: user_id' in group_system, 'QQMA JSON user_id contract missing'
    assert 'Positive affinity may use event_type="relationship_positive"' in group_system, 'lowered positive affinity guidance missing'
    assert 'confidence>=0.70' in group_system, 'lowered positive affinity confidence threshold missing'
    assert 'Direct hostility, insults, commands to degrade Alyx' in group_system, 'negative direct-hostility affinity guidance missing'
    assert 'do not hide direct insults behind casual/unclear' in group_system, 'direct insults must not stay casual'
    assert 'A direct insult or hostile command aimed at Alyx is already reusable negative interaction evidence' not in group_system, 'long direct insult profile_ops guidance should be absent'
    assert '用户会用直接辱骂或敌意催促表达不满' not in group_system, 'direct insult negative profile_ops example should be absent'
    assert 'warm gestures, compliments, or playful relationship-building' in group_system, 'warm gesture positive-affinity guidance missing'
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
