def try_handle(content: str, context: dict | None = None) -> str | None:
    text = (content or '').strip()
    if not text.startswith('/summarize'):
        return None
    recent = (context or {}).get('recent', [])
    if not recent:
        return '最近没什么可总结的。'
    parts = []
    for item in recent[-3:]:
        msg = str(item.get('content', '')).strip()
        if msg:
            parts.append(msg)
    return '；'.join(parts)[:160] if parts else '最近没什么可总结的。'
