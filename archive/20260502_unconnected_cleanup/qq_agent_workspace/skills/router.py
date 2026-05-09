from skills import ping, summarize

SKILLS = [
    ('ping', ping.try_handle),
    ('summarize', summarize.try_handle),
]


def route(content: str, context: dict | None = None):
    for name, handler in SKILLS:
        result = handler(content, context)
        if result:
            return name, result
    return None, None
