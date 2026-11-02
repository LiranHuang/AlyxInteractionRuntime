from alyx_interaction_runtime.app.mention_rendering import render_text_with_at_mentions


def try_handle(content: str, context: dict | None = None) -> str | None:
    ctx = context if isinstance(context, dict) else {}
    self_id = str(ctx.get('bot_self_id') or '').strip()
    segments = ctx.get('message_segments') if isinstance(ctx.get('message_segments'), list) else []
    if self_id and any(isinstance(segment, dict) and segment.get('type') == 'at' and isinstance(segment.get('data'), dict) and str(segment['data'].get('qq') or '').strip() == self_id for segment in segments):
        content = render_text_with_at_mentions(content, segments, exclude_user_ids={self_id})
    if (content or '').strip().lower() == 'ping':
        return 'pong'
    return None
