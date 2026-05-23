from __future__ import annotations

import re


def extract_textual_bot_mention(content: str) -> tuple[bool, str, str, str]:
    """Detect textual @Alyx / Alyx wake-ups in raw text.

    Returns: (hit, source, matched_prefix, cleaned_text)
    - hit: whether the message should be treated as directly mentioning the bot
    - source: textual_at|textual_name|textual_at_tail|none
    - matched_prefix: the portion that matched the wake-up (for auditing/debug)
    - cleaned_text: message text with the wake-up prefix/suffix removed
    """
    raw = str(content or '').strip()
    if not raw:
        return False, 'none', '', ''

    # Support the common group-card suffix like: @Alyx(稳定性测试中)
    mention_suffix = r'(?:\s*[\(（][^\)）]*[\)）])?'

    # 1) @Alyx / ＠Alyx
    m_at = re.match(rf'^[\s\u3000]*[@＠]\s*(alyx){mention_suffix}(?=$|[\s\u3000:：,，.!?！？])', raw, flags=re.I)
    if m_at:
        prefix = raw[:m_at.end()].strip()
        clean = re.sub(rf'^[\s\u3000]*[@＠]\s*alyx{mention_suffix}[\s\u3000:：,，]*', '', raw, flags=re.I).strip()
        return True, 'textual_at', prefix, clean

    # 2) Alyx 开头 + 分隔符
    m_name = re.match(rf'^[\s\u3000]*(alyx){mention_suffix}(?=$|[\s\u3000:：,，.!?！？])', raw, flags=re.I)
    if m_name:
        prefix = raw[:m_name.end()].strip()
        clean = re.sub(rf'^[\s\u3000]*alyx{mention_suffix}[\s\u3000:：,，]*', '', raw, flags=re.I).strip()
        return True, 'textual_name', prefix, clean

    # 3) Alyx 开头 + 无分隔常见唤醒短句白名单
    m_head = re.match(rf'^[\s\u3000]*(alyx){mention_suffix}(.+)$', raw, flags=re.I)
    if m_head:
        suffix = str(m_head.group(2) or '').strip()
        wake_starts = (
            '在不在', '在吗', '醒醒', '你好', '帮我', '查', '查询', '绑定', 'help', '帮助'
        )
        if any(suffix.lower().startswith(x.lower()) for x in wake_starts):
            prefix = raw[:m_head.end() - len(suffix)].strip()
            return True, 'textual_name', prefix, suffix

    # 4) 尾部 @Alyx
    m_tail = re.search(rf'([\s\u3000]*[@＠]\s*alyx{mention_suffix}[\s\u3000]*)$', raw, flags=re.I)
    if m_tail:
        clean = re.sub(rf'([\s\u3000]*[@＠]\s*alyx{mention_suffix}[\s\u3000]*)$', '', raw, flags=re.I).strip(' \u3000,，:：')
        return True, 'textual_at_tail', m_tail.group(0).strip(), clean

    return False, 'none', '', raw
