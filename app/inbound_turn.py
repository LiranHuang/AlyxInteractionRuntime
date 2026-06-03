from __future__ import annotations

import re
from typing import Any


def extract_textual_bot_mention(content: str) -> tuple[bool, str, str, str]:
    raw = str(content or '').strip()
    if not raw:
        return False, 'none', '', ''

    alias_tokens = ('alyx', '猫猫', '猫娘', '小猫娘')
    alias_group = r'(?:alyx|猫猫|猫娘|小猫娘)'

    m_at = re.match(rf'^[\s\u3000]*[@＠]\s*({alias_group})(?=$|[\s\u3000:：,，。.!?！？])', raw, flags=re.I)
    if m_at:
        prefix = raw[:m_at.end()].strip()
        clean = re.sub(rf'^[\s\u3000]*[@＠]\s*{alias_group}[\s\u3000:：,，。]*', '', raw, flags=re.I).strip()
        return True, 'textual_at', prefix, clean

    m_name = re.match(rf'^[\s\u3000]*({alias_group})(?=$|[\s\u3000:：,，。.!?！？]|[你在醒帮查看给要能会讲说评怎干搞陪])', raw, flags=re.I)
    if m_name:
        prefix = raw[:m_name.end()].strip()
        clean = re.sub(rf'^[\s\u3000]*{alias_group}[\s\u3000:：,，。]*', '', raw, flags=re.I).strip()
        return True, 'textual_alias', prefix, clean

    m_head = re.match(rf'^[\s\u3000]*({alias_group})(.+)$', raw, flags=re.I)
    if m_head:
        suffix = str(m_head.group(2) or '').strip()
        wake_starts = ('在不在', '在吗', '醒醒', '你好', '帮我', '帮忙', '查', '查询', '绑定', '怎么看', '你怎么看', 'help', '帮助')
        if any(suffix.lower().startswith(x.lower()) for x in wake_starts):
            return True, 'textual_alias', str(m_head.group(1) or 'Alyx'), suffix

    m_tail = re.search(rf'([\s\u3000]*[@＠]\s*{alias_group}[\s\u3000]*)$', raw, flags=re.I)
    if m_tail:
        clean = re.sub(rf'([\s\u3000]*[@＠]\s*{alias_group}[\s\u3000]*)$', '', raw, flags=re.I).strip(' \u3000,，。:：')
        return True, 'textual_at_tail', m_tail.group(0).strip(), clean

    if re.search(r'(?<![A-Za-z0-9_])alyx(?![A-Za-z0-9_])', raw, flags=re.I):
        return True, 'textual_alias_embedded', 'Alyx', raw
    if any(token in raw for token in alias_tokens[1:]) and re.search(r'(问|叫|让|找|给|看看|听听|觉得|怎么看|你)', raw):
        matched = next((token for token in alias_tokens[1:] if token in raw), '')
        return True, 'textual_alias_embedded', matched, raw

    return False, 'none', '', raw


def build_inbound_turn(envelope: dict[str, Any], body: dict[str, Any], bridge_cfg: dict[str, Any]) -> dict[str, Any]:
    channel = envelope.get('channel') if isinstance(envelope.get('channel'), dict) else {}
    content = envelope.get('content') if isinstance(envelope.get('content'), dict) else {}
    account_ref = envelope.get('account_ref') if isinstance(envelope.get('account_ref'), dict) else {}
    user_ref = envelope.get('user_ref') if isinstance(envelope.get('user_ref'), dict) else {}
    conversation_ref = envelope.get('conversation_ref') if isinstance(envelope.get('conversation_ref'), dict) else {}
    metadata = envelope.get('metadata') if isinstance(envelope.get('metadata'), dict) else {}

    scene = str(channel.get('scene') or 'private')
    raw_text = str(content.get('text') or '')
    message_segments = envelope.get('message_segments') if isinstance(envelope.get('message_segments'), list) else []
    self_id = str(account_ref.get('self_id') or ((bridge_cfg.get('trigger') or {}) if isinstance(bridge_cfg.get('trigger'), dict) else {}).get('self_id', '') or '')

    qq_at_segment_hit = bool(scene == 'private')
    textual_bot_mention_hit = False
    mention_source = 'qq_at_segment' if scene == 'private' else 'none'
    matched_prefix = ''
    clean_content = raw_text.strip()
    audit_events: list[dict[str, Any]] = []

    if scene == 'group':
        qq_at_segment_hit = any(
            isinstance(seg, dict)
            and seg.get('type') == 'at'
            and str(((seg.get('data') or {}) if isinstance(seg.get('data'), dict) else {}).get('qq', '')) == self_id
            for seg in message_segments
        )
        if qq_at_segment_hit:
            kept_parts: list[str] = []
            for seg in message_segments:
                if not isinstance(seg, dict):
                    continue
                seg_type = seg.get('type')
                data = seg.get('data') if isinstance(seg.get('data'), dict) else {}
                if seg_type == 'text':
                    kept_parts.append(str(data.get('text', '')))
                elif seg_type == 'at':
                    qq = str(data.get('qq', '') or '').strip()
                    if qq and qq != self_id:
                        name = str(data.get('name') or data.get('display') or qq).strip() or qq
                        kept_parts.append(f' @{name} ')
            clean_content = ''.join(kept_parts).strip()
            mention_source = 'qq_at_segment'
        else:
            textual_hit, textual_source, matched_prefix, textual_clean = extract_textual_bot_mention(raw_text)
            textual_bot_mention_hit = bool(textual_hit)
            if textual_bot_mention_hit:
                clean_content = str(textual_clean or '').strip()
                mention_source = textual_source
                payload = {
                    'raw_content': str(raw_text or '')[:500],
                    'clean_content': str(clean_content or '')[:500],
                    'mention_source': mention_source,
                    'matched_prefix': str(matched_prefix or '')[:80],
                }
                audit_events.append({'event_type': 'textual_bot_mention_detected', 'payload': payload})
                audit_events.append({'event_type': 'bot_mention_normalized', 'payload': payload})
            elif re.search(r'alyx', str(raw_text or ''), flags=re.I):
                audit_events.append({'event_type': 'textual_bot_mention_ignored', 'payload': {
                    'raw_content': str(raw_text or '')[:500],
                    'clean_content': str(raw_text or '')[:500],
                    'mention_source': 'none',
                    'matched_prefix': '',
                }})

    mentioned = bool(scene == 'private' or qq_at_segment_hit or textual_bot_mention_hit)
    media = envelope.get('media') if isinstance(envelope.get('media'), dict) else {}
    has_inbound_image = bool(media.get('images') or [])
    has_inbound_file = bool(media.get('files') or []) or any(isinstance(seg, dict) and seg.get('type') == 'file' for seg in message_segments)
    has_inbound_audio = bool(media.get('audio') or []) or any(isinstance(seg, dict) and seg.get('type') in {'record', 'voice', 'audio'} for seg in message_segments)
    if mentioned and not str(clean_content or '').strip():
        if scene == 'private' and has_inbound_image:
            clean_content = '请看这张图片'
        elif scene == 'private' and has_inbound_file:
            clean_content = '请看这个文件'
        elif scene == 'private' and has_inbound_audio:
            clean_content = '请听这段语音'
        else:
            clean_content = ''

    user_id = str(user_ref.get('id') or '')
    group_id = str(conversation_ref.get('id') or '') if scene == 'group' else ''
    display_name = str(user_ref.get('display_name') or user_id)
    sender_card = str(metadata.get('sender_card', '') or '').strip()
    nickname = str(metadata.get('sender_nickname', '') or metadata.get('nickname', '') or '').strip()
    sender_title = str(metadata.get('sender_title', '') or metadata.get('title', '') or '').strip()
    message_id = str(envelope.get('message_id', '') or '')

    base_context = {
        'inbound_message_id': message_id,
        'sender_user_id': user_id,
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
    }
    team_match_context = {
        'scene': scene,
        'group_id': group_id,
        'user_id': user_id,
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'sender_title': sender_title,
        'message_id': message_id,
        'message_segments': message_segments,
        'media': media,
        'raw_text': raw_text,
        'content': clean_content,
        'dry_run': False,
    }

    return {
        'scene': scene,
        'raw_text': raw_text,
        'clean_content': clean_content,
        'message_segments': message_segments,
        'self_id': self_id,
        'mentioned': mentioned,
        'qq_at_segment_hit': qq_at_segment_hit,
        'textual_bot_mention_hit': textual_bot_mention_hit,
        'mention_source': mention_source,
        'matched_prefix': matched_prefix,
        'media': media,
        'has_inbound_image': has_inbound_image,
        'user_id': user_id,
        'group_id': group_id,
        'display_name': display_name,
        'sender_card': sender_card,
        'nickname': nickname,
        'sender_title': sender_title,
        'message_id': message_id,
        'metadata': metadata,
        'base_context': base_context,
        'team_match_context': team_match_context,
        'audit_events': audit_events,
    }
