def try_handle(content: str, context: dict | None = None) -> str | None:
    text = (content or '').strip()
    if not text.startswith('/summarize'):
        return None
    recent = (context or {}).get('recent', [])
    if not recent:
        return '最近没什么可总结的。'
    snippets = []
    for item in recent[-3:]:
        role = item.get('role', 'msg')
        msg = str(item.get('content', '')).strip()
        if msg:
            snippets.append(f'{role}:{msg}')
    return ' | '.join(snippets)[:160] if snippets else '最近没什么可总结的。'
