from __future__ import annotations

ARSENAL_RECHARGE_KEYWORDS = ('氪', '氪金', '代充', '购买', '充值')


def is_arsenal_recharge_keyword_message(text: str) -> bool:
    compact = str(text or '').strip().lower()
    if not compact:
        return False
    return any(keyword in compact for keyword in ARSENAL_RECHARGE_KEYWORDS)
