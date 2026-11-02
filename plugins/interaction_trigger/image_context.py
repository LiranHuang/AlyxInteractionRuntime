from __future__ import annotations

import re

from alyx_plugin_sdk.multimodal import IMAGE_TOOL_SOURCE_LIMIT
from plugins.interaction_trigger import image_sources as sources

def project_image_context(data: dict) -> dict:
    if data.get('action') == 'observe_only':
        media = data.get('media') if isinstance(data.get('media'), dict) else {}
        segments = data.get('message_segments') if isinstance(data.get('message_segments'), list) else []
        text = re.sub(r'\s+', ' ', str(data.get('content') or '')).strip()
        structural_image = bool(media.get('images')) or any(isinstance(s, dict) and s.get('type') == 'image' for s in segments)
        candidate = str(data.get('user_id') or '') != str(data.get('self_id') or '') and (not text or (structural_image and text in {'[图片]', '[CQ:image]', '【图片】', '图片'}))
        return {'outcome': 'available', 'observe_only': candidate and sources.has_qq_image(media, segments)}
    if data.get('action') == 'has_image':
        return {'outcome': 'available', 'has_image': sources.has_qq_image(data.get('media'), data.get('message_segments'))}
    if data.get('action') == 'prepare_source_batch':
        try:
            facts, audit = sources.prepare_inbound_image_sources(data.get('media'), data.get('message_segments'), str(data.get('message_id') or ''), image_context=str(data.get('image_context') or 'current_user_message'))
        except Exception as exc:
            facts, audit = [], [{'source': 'unresolved', 'note': type(exc).__name__}]
        try:
            forward_facts, forward_audit = sources.prepare_inbound_image_sources(
                {'images': [], 'audio': [], 'files': []}, data.get('forward_image_segments'),
                f"{str(data.get('message_id') or '')}-forward", image_context='forward_record_image',
            )
        except Exception as exc:
            forward_facts, forward_audit = [], [{'source': 'unresolved', 'note': type(exc).__name__}]
        return {'outcome': 'available', 'sources': facts, 'audit': audit,
                'forward_sources': forward_facts, 'forward_audit': forward_audit}
    image_sources = data.get('image_tool_sources') if isinstance(data.get('image_tool_sources'), list) else []
    if not image_sources:
        return {'outcome': 'available', 'projection': {}}
    current = [x for x in image_sources if not x.get('is_quoted_image') and not x.get('is_forward_record_image')]
    quoted = [x for x in image_sources if x.get('is_quoted_image')]
    forwarded = [x for x in image_sources if x.get('is_forward_record_image')]
    lines = []
    if current:
        lines.append('本轮用户自己发送了图片。不要要求用户重发，也不要说你看不到图；请调用 image 工具读取这些本地图片路径，并结合当前文字作答：')
        lines.extend(f"- current_image_{int(x.get('index', 0) or 0)}: {str(x.get('path') or '')}" for x in current)
    if quoted:
        lines.append('本轮引用内容中包含图片；这些是被引用消息里的图片，不是当前用户自己新发送的图片。只有当当前文字要求查看/评价/分析引用内容时，才把它们作为引用图片读取：')
        lines.extend(f"- quoted_image_{int(x.get('index', 0) or 0)}: {str(x.get('path') or '')}" for x in quoted)
    if forwarded:
        lines.append(f'合并转发聊天记录中包含图片；这里只附前 {IMAGE_TOOL_SOURCE_LIMIT} 张代表图片供视觉分析，其余图片只保留为 [图片] 占位。请调用 image 工具读取这些本地图片路径，并结合合并转发文字作答：')
        lines.extend(f"- forward_record_image_{int(x.get('index', 0) or 0)}: {str(x.get('path') or '')}" for x in forwarded[:IMAGE_TOOL_SOURCE_LIMIT])
    text = f"{str(data.get('current_text') or '')}\n\n" + '\n'.join(lines)
    projection = {'current_user_message': text, 'content': text, 'raw_content': text,
                  'image_tool_required': bool(current or forwarded),
                  'quoted_image_tool_available': bool(quoted),
                  'forward_record_image_tool_available': bool(forwarded),
                  'image_content_review_required': True,
                  'image_content_review_scope': {'current': bool(current), 'quoted': bool(quoted), 'forward_record': bool(forwarded)}}
    return {'outcome': 'available', 'projection': projection}
