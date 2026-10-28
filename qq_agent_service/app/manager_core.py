from __future__ import annotations

PERSONA_KEYWORDS = [
    '你是谁', '你叫什么', '你是猫娘吗', 'Alyx是谁', 'Alyx 是谁', 'alyx是谁', 'alyx 是谁',
    'LeonYellow是谁', 'LeonYellow 是谁', 'leonyellow是谁', 'leonyellow 是谁',
    '你和LeonYellow什么关系', '你和 LeonYellow 什么关系', '你是LeonYellow的什么',
    '你的主人是谁', '你主人是谁', '你的人设是什么', '你记得我吗'
]

def _normalize_command_text(content: str) -> str:
    text = str(content or '').strip()
    text = text.replace('@Alyx', '').strip()
    text = text.replace('@alyx', '').strip()
    return text


def is_persona_question(content: str) -> bool:
    text = _normalize_command_text(content)
    return any(keyword in text for keyword in PERSONA_KEYWORDS)


def classify_task_type(content: str) -> str:
    text = _normalize_command_text(content)
    if not text:
        return 'chat'
    if is_persona_question(text):
        return 'persona'
    if text.startswith('/summarize') or '总结' in text:
        return 'summary'
    if any(term in text for term in ['分析', '怎么看', '判断', '建议']):
        return 'analysis'
    technical_terms = ['控制', '滤波', '力矩', '阻抗', '轨迹', '观测器', '卡尔曼', '背隙', '滑模', '前馈', '反馈', '机器人']
    if any(term in text for term in technical_terms) and len(text) >= 12:
        return 'technical'
    if any(term in text for term in ['解释', '啥意思', '是什么', '什么意思', '介绍一下', '介绍', '区别', '为什么']):
        return 'explain'
    # Length-based long-answer trigger removed; observed routing is controlled by short-text gates.
    return 'chat'
