from __future__ import annotations


def classify_task_type(content: str) -> str:
    text = str(content or '').strip()
    if not text:
        return 'chat'

    unsafe_terms = ['本机', '路径', 'token', 'ip', 'IP', '端口', '环境变量', '进程', '日志', '绕过', '破解', '跳过限制', 'api key', 'apikey', '密钥']
    if any(term in text for term in unsafe_terms):
        return 'unsafe'

    if any(term in text for term in ['记住', '以后记得', '帮我保存', '我的偏好是', '我叫', '我常用']) or text.startswith('记住群设定：') or text.startswith('记住用户 '):
        return 'memory_write'

    if any(term in text for term in ['你记得', '我之前说过', '我的偏好', '还记得我', '以前说过什么']):
        return 'memory_query'

    if text.startswith('/summarize') or '总结' in text:
        return 'summary'
    if any(term in text for term in ['解释', '啥意思', '是什么', '什么意思', '介绍一下', '介绍', '区别', '为什么']):
        return 'explain'
    if any(term in text for term in ['分析', '怎么看', '判断', '建议']):
        return 'analysis'
    return 'chat'


def is_greeting(content: str) -> bool:
    text = str(content or '').strip()
    return text in {'你好', '晚上好', '早上好', '中午好', '嗨', 'hello', 'hi'}


def is_thanks(content: str) -> bool:
    text = str(content or '').strip()
    return text in {'谢谢', '谢啦', '多谢', 'thanks', 'thank you'}


def is_laugh(content: str) -> bool:
    text = str(content or '').strip()
    return any(term == text for term in ['哈哈', '哈哈哈', '草', '笑死', '笑死我了'])
