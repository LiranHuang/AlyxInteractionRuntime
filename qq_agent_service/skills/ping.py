def try_handle(content: str, context: dict | None = None) -> str | None:
    if (content or '').strip().lower() == 'ping':
        return 'pong'
    return None
