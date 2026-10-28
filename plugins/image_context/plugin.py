from __future__ import annotations

from typing import Any
from qqa_plugin_sdk import PluginContext, PluginResult, PluginServices
from qqa_plugin_sdk.multimodal import IMAGE_TOOL_SOURCE_LIMIT
from plugins.image_context import sources

OPERATION = 'image_context.project.v1'


class ImageContextPlugin:
    name = 'image_context'
    priority = 48

    def __init__(self, config: dict[str, Any] | None = None, services: PluginServices | None = None) -> None:
        self.config = config or {}
        self.services = services or PluginServices()

    def prepare_inbound_image_sources(self, media, message_segments, message_id, *, image_context='current_user_message'):
        return sources.prepare_inbound_image_sources(media, message_segments, message_id, image_context=image_context)

    def on_message(self, context: PluginContext) -> PluginResult:
        if context.extras.get('_qqa_internal_operation') != OPERATION:
            return PluginResult.pass_(plugin=self.name, reason='unsupported_operation')
        data = context.extras.get('_qqa_internal_payload') or {}
        if data.get('action') == 'has_image':
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'has_image': sources.has_qq_image(data.get('media'), data.get('message_segments'))}})
        if data.get('action') == 'prepare_sources':
            facts, audit = self.prepare_inbound_image_sources(data.get('media'), data.get('message_segments'), str(data.get('message_id') or ''), image_context=str(data.get('image_context') or 'current_user_message'))
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'sources': facts, 'audit': audit}})
        image_sources = data.get('image_tool_sources') if isinstance(data.get('image_tool_sources'), list) else []
        if not image_sources:
            return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'projection': {}}})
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
        return PluginResult.reply_('', plugin=self.name, payload={'decision': {'outcome': 'available', 'projection': projection}})


def create_plugin(config=None, services=None):
    return ImageContextPlugin(config=config, services=services)
