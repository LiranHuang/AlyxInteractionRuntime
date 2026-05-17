from pathlib import Path
import json
import tempfile

import qq_agent_service.skills.weekly_legion_report as weekly


def test_validate_weekly_report_image_delegates_to_qqma_raw_image():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'weekly.jpg'
        image.write_bytes(b'not-a-real-image-but-qqma-gets-the-raw-file')
        calls = []
        original_generate = weekly.generate_model_reply
        original_ocr = weekly.run_ocr_multi_strategy
        try:
            def fake_generate(payload, timeout_seconds):
                calls.append(payload)
                assert timeout_seconds == 90
                assert payload['task_type'] == 'weekly_report_image_parse'
                assert payload['attachments'][0]['path'] == str(image.resolve())
                assert '只返回严格 JSON' in payload['content']
                assert 'QQA 只负责保存原图' in payload['content']
                return {'reply': json.dumps({
                    'is_valid': True,
                    'subgroup': 'B团',
                    'progress': '7/10',
                    'completed_rewards': 7,
                    'total_rewards': 10,
                    'top_contributors': [
                        {'rank': 1, 'name': 'GZ_Kyson', 'score': '123'},
                        {'rank': 2, 'name': 'djrm', 'score': ''},
                        {'rank': 3, 'name': 'ConquerorFv215bAndBpLol', 'score': ''},
                    ],
                    'confidence': 0.91,
                    'reason': '',
                }, ensure_ascii=False)}
            def forbidden_ocr(*_args, **_kwargs):
                raise AssertionError('QQA local OCR path must not run')
            weekly.generate_model_reply = fake_generate
            weekly.run_ocr_multi_strategy = forbidden_ocr
            result = weekly.validate_weekly_report_image(str(image), raw_text='B团本周汇报', subgroup_hint='unknown')
        finally:
            weekly.generate_model_reply = original_generate
            weekly.run_ocr_multi_strategy = original_ocr
        assert calls
        assert result['is_valid'] is True
        assert result['detected_progress'] == '7/10'
        assert result['completed_rewards'] == 7
        assert result['total_rewards'] == 10
        assert result['subgroup_from_image'] == 'HHC-B'
        assert result['ocr_backend'] == 'qqma_vision'
        assert [x['name'] for x in result['ranking_members']] == ['GZ_Kyson', 'djrm', 'ConquerorFv215bAndBpLol']


def test_store_item_uses_qqma_subgroup_when_text_lacks_subgroup():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_generate = weekly.generate_model_reply
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly.generate_model_reply = lambda _payload, _timeout: {'reply': json.dumps({
                'is_valid': True,
                'subgroup': 'HHC-C',
                'progress': '10/10',
                'completed_rewards': 10,
                'total_rewards': 10,
                'top_contributors': [{'rank': 1, 'name': 'Ace', 'score': '99'}],
                'confidence': 0.95,
                'reason': '',
            }, ensure_ascii=False)}
            item = weekly._store_item({
                'group_id': '111840729',
                'user_id': '534612161',
                'message_id': 'weekly-test-msg',
                'content': '本周汇报',
                'raw_text': '本周汇报',
                'media': {'images': [{'path': str(source)}]},
                'message_segments': [],
            })
        finally:
            weekly.STATE_BASE = original_state
            weekly._is_report_group = original_is_report
            weekly.current_week_id = original_week
            weekly.generate_model_reply = original_generate
        assert item['subgroup'] == 'HHC-C'
        assert item['subgroup_source'] == 'qqma_image_parse'
        assert item['image_validation']['detected_progress'] == '10/10'
        assert item['image_validation']['ranking_members'][0]['name'] == 'Ace'


if __name__ == '__main__':
    test_validate_weekly_report_image_delegates_to_qqma_raw_image()
    test_store_item_uses_qqma_subgroup_when_text_lacks_subgroup()
    print('OK: weekly report raw-image QQMA workflow verified')
