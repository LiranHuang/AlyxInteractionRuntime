from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata
from qq_agent_service.app import user_profile_service as ups


def test_reply_normalizer_extracts_impression_metadata() -> None:
    raw = '{"user_id":"10001","reply":"记住啦喵","safety":"ok","reason":"","affinity":{"delta_affinity":0,"confidence":0.5,"reason_tag":"unclear","reason":""},"impression":{"summary_delta":"偏好短回复和直接执行","tags":["短回复","执行导向"],"traits":["目标明确"],"preferences":["少解释，先做事"],"notes":[{"category":"style","text":"喜欢简洁结果导向", "confidence":0.88}],"confidence":0.9,"reason":"用户明确要求"},"item_changes":[]}'
    normalized = normalize_model_reply_with_metadata(raw)
    assert normalized['reply'] == '记住啦喵'
    impression = normalized['metadata']['impression']
    assert impression['summary_delta'] == '偏好短回复和直接执行'
    assert impression['tags'] == ['短回复', '执行导向']
    assert impression['traits'] == ['目标明确']
    assert impression['preferences'] == ['少解释，先做事']
    assert impression['notes'][0]['category'] == 'style'
    assert impression['confidence'] == 0.9


def test_apply_user_impression_delta_writes_json_and_markdown() -> None:
    old_root = ups.PROFILE_ROOT
    old_log = ups.LOG_PATH
    with tempfile.TemporaryDirectory() as td:
        ups.PROFILE_ROOT = Path(td)
        ups.LOG_PATH = Path(td) / 'qqagent.log'
        try:
            ret = ups.apply_user_impression_delta(
                '10001',
                {
                    'summary_delta': '偏好直接、短句、可执行结果',
                    'tags': ['直接', '短回复'],
                    'traits': ['决策很快'],
                    'preferences': ['不要长篇背景'],
                    'notes': [{'category': 'style', 'text': '喜欢先给结论', 'confidence': 0.9}],
                    'confidence': 0.92,
                    'reason': '用户明确表达偏好',
                },
                group_id='123',
                message_id='m1',
            )
            assert ret['updated'] is True
            profile = ups.load_user_profile('10001')
            impressions = profile['impressions']
            assert '偏好直接' in impressions['summary']
            assert any(x['name'] == '直接' for x in impressions['tags'])
            assert any(x['text'] == '喜欢先给结论' for x in impressions['notes'])
            md = Path(td) / '10001.md'
            assert md.exists()
            text = md.read_text(encoding='utf-8')
            assert '## 印象摘要' in text
            assert '偏好直接、短句、可执行结果' in text
            assert '喜欢先给结论' in text
        finally:
            ups.PROFILE_ROOT = old_root
            ups.LOG_PATH = old_log


def test_low_confidence_impression_is_ignored() -> None:
    old_root = ups.PROFILE_ROOT
    old_log = ups.LOG_PATH
    with tempfile.TemporaryDirectory() as td:
        ups.PROFILE_ROOT = Path(td)
        ups.LOG_PATH = Path(td) / 'qqagent.log'
        try:
            ret = ups.apply_user_impression_delta('10002', {'summary_delta': '临时情绪', 'confidence': 0.2}, message_id='m2')
            assert ret['updated'] is False
            assert ret['reason'] == 'low_confidence'
            assert not (Path(td) / '10002.md').exists()
        finally:
            ups.PROFILE_ROOT = old_root
            ups.LOG_PATH = old_log


if __name__ == '__main__':
    test_reply_normalizer_extracts_impression_metadata()
    test_apply_user_impression_delta_writes_json_and_markdown()
    test_low_confidence_impression_is_ignored()
    print('OK: user profile impressions')
