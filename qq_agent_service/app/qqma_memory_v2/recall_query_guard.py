"""Conservative pre-embedding guard for clearly non-memory-bearing chatter."""
from __future__ import annotations

import re

# Exact normalized utterances only: do not turn this into a broad sentiment or
# length classifier. Questions, names, owner references, and factual fragments
# must continue to reach Nomic even when short.
_GENERIC_ACKNOWLEDGEMENTS = frozenset({
    '嗯', '嗯嗯', '嗯嗯嗯', '哦', '哦哦', '啊', '嗯好', '嗯好的', '嗯嗯好', '嗯嗯好的',
    '好', '好的', '好哒', '好呀', '好哦', '好哒',
    '收到', '知道了', '明白了', '了解了', '行', '可以', '没问题',
    '早', '早安', '晚安', '拜拜', '嗨', '哈喽', '呵呵',
    'ok', 'okay', 'kk', 'thx', 'thanks', '哈哈', '哈哈哈', 'hhh',
})
_QUESTION_MARKS = frozenset('?？')
_QUESTION_WORDS = frozenset({'吗', '呢', '么', '哪', '什么', '怎么', '为何', '为什么', '是否', '有没有'})


def should_skip_recall_query(text: str) -> bool:
    """Return true only for unmistakable no-recall chatter.

    This runs before embedding for both L2 and L3. It intentionally has no
    generic short-text threshold: short questions, named entities, owner
    references, and substantive statements are memory-bearing candidates.
    """
    value = ' '.join(str(text or '').split()).strip()
    if not value:
        return True

    # Remove separators around an utterance, while retaining letters/digits so
    # names and factual tokens cannot be mistaken for emoji-only input.
    compact = re.sub(r'[\s\.,，。!?！？~～…、:：;；，]+', '', value).lower()
    if not compact:
        return True
    if not re.search(r'[A-Za-z0-9\u4e00-\u9fff]', compact):
        return True
    if any(mark in value for mark in _QUESTION_MARKS) or any(word in compact for word in _QUESTION_WORDS):
        return False
    return compact in _GENERIC_ACKNOWLEDGEMENTS
