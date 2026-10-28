from __future__ import annotations

# Economy presentation policy; owned by the economy plugin.

MERIT_BALANCE_HINT = '发送[我的资产]查看余额'


def append_merit_balance_hint(text: str) -> str:
    body = str(text or '').rstrip()
    if MERIT_BALANCE_HINT in body:
        return body
    return f'{body}\n{MERIT_BALANCE_HINT}' if body else MERIT_BALANCE_HINT
