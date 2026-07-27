from pathlib import Path
import json
import tempfile

from PIL import Image, ImageDraw

import qq_agent_service.skills.weekly_legion_report as weekly


def test_parse_qqma_parenthesized_object_literal_with_multiline_report_text():
    reply = """(is_valid: True,
 screenshot_kind: 'weekly_task_progress',
 progress: 0,
 confidence: 0.82,
 reason: 'weekly collage was vision-checked',
 visible_evidence: ['军团任务'],
 participants: ['HHC-A'],
 report_text: '一、分团进度 🚀
HHC-A： 8/10
二、本周贡献榜')"""
    parsed = weekly._parse_qqma_weekly_json(reply)
    assert parsed['is_valid'] is True
    assert parsed['screenshot_kind'] == 'weekly_task_progress'
    assert parsed['progress'] == 0
    assert parsed['visible_evidence'] == ['军团任务']
    assert parsed['participants'] == ['HHC-A']
    assert 'HHC-A： 8/10' in parsed['report_text']
    assert weekly._qqma_weekly_summary_text(reply).startswith('一、分团进度')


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
                assert payload['persistent_session_key'] == weekly.WEEKLY_QQMA_SESSION_KEY
                assert 'attachments' not in payload
                assert payload['source_facts'][0]['path'] == str(image.resolve())
                assert f'raw_image_path: {image.resolve()}' in payload['content']
                assert '只返回严格 JSON' in payload['content']
                assert '任务总进度上限一定是 10' in payload['content']
                assert '识别到进度上限/分母是 7' in payload['content']
                assert 'Alyx 只负责保存原图' in payload['content']
                return {'reply': json.dumps({
                    'is_valid': True,
                    'screenshot_kind': 'weekly_task_progress',
                    'visible_evidence': ['军团任务', '奖励进度 7/10'],
                    'subgroup': 'B团',
                    'progress': '1/7',
                    'completed_rewards': 1,
                    'total_rewards': 7,
                    'top_contributors': [
                        {'rank': 1, 'name': 'GZ_Kyson', 'score': '123'},
                        {'rank': 2, 'name': 'djrm', 'score': ''},
                        {'rank': 3, 'name': 'ConquerorFv215bAndBpLol', 'score': ''},
                    ],
                    'confidence': 0.91,
                    'reason': '',
                }, ensure_ascii=False)}
            def forbidden_ocr(*_args, **_kwargs):
                raise AssertionError('Alyx local OCR path must not run')
            weekly.generate_model_reply = fake_generate
            weekly.run_ocr_multi_strategy = forbidden_ocr
            result = weekly.validate_weekly_report_image(str(image), raw_text='B团本周汇报', subgroup_hint='unknown')
        finally:
            weekly.generate_model_reply = original_generate
            weekly.run_ocr_multi_strategy = original_ocr
        assert calls
        assert result['is_valid'] is True
        assert result['detected_progress'] == '1/10'
        assert result['completed_rewards'] == 1
        assert result['total_rewards'] == 10
        assert result['subgroup_from_image'] == 'HHC-B'
        assert result['ocr_backend'] == 'qqma_vision'
        assert [x['name'] for x in result['ranking_members']] == ['GZ_Kyson', 'djrm', 'ConquerorFv215bAndBpLol']


def test_weekly_quote_bubble_layout_uses_plugin_asset_aspect_and_tail_anchor():
    width = 1080
    margin = 54
    expected_w = min(width - margin * 2 - 120, max(620, int(width * 0.70)))
    expected_h = round(expected_w * 185 / 620)

    left = weekly._weekly_quote_bubble_layout('left', 300, width, margin)
    right = weekly._weekly_quote_bubble_layout('right', 300, width, margin)

    assert left['asset'] == 'quote_bubble_left.png'
    assert right['asset'] == 'quote_bubble_right.png'
    assert left['bubble_box'][2] - left['bubble_box'][0] == expected_w
    assert right['bubble_box'][2] - right['bubble_box'][0] == expected_w
    assert left['bubble_box'][3] - left['bubble_box'][1] == expected_h
    assert right['bubble_box'][3] - right['bubble_box'][1] == expected_h
    assert left['avatar_box'][0] < left['text_box'][0]
    assert right['avatar_box'][0] > right['text_box'][2] - 180
    assert left['avatar_box'][1] >= left['bubble_box'][3] - 26
    assert right['avatar_box'][1] >= right['bubble_box'][3] - 26


def test_weekly_quote_text_box_fits_three_lines_inside_plugin_bubble_safe_area():
    probe = Image.new('RGBA', (1080, 500), (255, 255, 255, 0))
    draw = ImageDraw.Draw(probe)
    layout = weekly._weekly_quote_bubble_layout('left', 80, 1080, 54)
    body_font = weekly._weekly_font(23)
    text_x, text_y, text_right, text_bottom = layout['text_box']
    quote_bottom = weekly._weekly_wrapped_height(draw, '测试文本 ' * 80, body_font, text_right - text_x, max_lines=3)

    assert text_x < text_right
    assert text_y + 34 + quote_bottom <= text_bottom


def test_weekly_quote_bubble_adapts_to_short_and_long_text():
    probe = Image.new('RGBA', (1080, 500), (255, 255, 255, 0))
    draw = ImageDraw.Draw(probe)
    small_font = weekly._weekly_font(20)
    body_font = weekly._weekly_font(23)

    short = weekly._weekly_quote_bubble_layout(
        'left',
        80,
        1080,
        54,
        draw=draw,
        speaker='LeonYellow',
        date='2026-07-24',
        text='你这没等它做完',
        header_font=small_font,
        body_font=body_font,
    )
    long = weekly._weekly_quote_bubble_layout(
        'right',
        80,
        1080,
        54,
        draw=draw,
        speaker='LeonYellow',
        date='2026-07-24',
        text='这是一段明显更长的高能发言，用来验证气泡会随文本扩展，并且三行文本仍然留在安全区域内部。',
        header_font=small_font,
        body_font=body_font,
    )

    assert short['bubble_box'][2] - short['bubble_box'][0] < long['bubble_box'][2] - long['bubble_box'][0]
    assert short['bubble_box'][3] - short['bubble_box'][1] < weekly._weekly_quote_bubble_height(1080, 54)
    text_x, text_y, text_right, text_bottom = long['text_box']
    text_h = weekly._weekly_wrapped_height(draw, '这是一段明显更长的高能发言，用来验证气泡会随文本扩展，并且三行文本仍然留在安全区域内部。', body_font, text_right - text_x, max_lines=3)
    assert text_y + 34 + text_h <= text_bottom


def test_weekly_hero_height_grows_for_long_mini_report_summary():
    probe = Image.new('RGBA', (1080, 500), (255, 255, 255, 0))
    draw = ImageDraw.Draw(probe)
    body_font = weekly._weekly_font(23)
    h2_font = weekly._weekly_font(30, bold=True)
    short = weekly._weekly_dynamic_section_heights(
        draw,
        width=1080,
        margin=58,
        section_gap=24,
        stats=[],
        subgroups=[],
        topics=[],
        portraits=[],
        quotes=[],
        commentary={},
        alyx_image_path='/tmp/alyx.png',
        hero_title='本周军团小报',
        hero_summary='短摘要',
        h2_font=h2_font,
        body_font=body_font,
    )[0]
    long = weekly._weekly_dynamic_section_heights(
        draw,
        width=1080,
        margin=58,
        section_gap=24,
        stats=[],
        subgroups=[],
        topics=[],
        portraits=[],
        quotes=[],
        commentary={},
        alyx_image_path='/tmp/alyx.png',
        hero_title='本周军团小报',
        hero_summary='2026-07-20 至 2026-07-26 的上周素材：分团周任务截图从 W30 干部记录转为活跃、群内内容覆盖主线、干部群和周报制作细节，整体需要完整展示。',
        h2_font=h2_font,
        body_font=body_font,
    )[0]

    assert long['height'] > short['height']


def test_weekly_report_image_parse_waits_for_suppressed_qqma_session_output():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'weekly.jpg'
        image.write_bytes(b'raw weekly screenshot')
        original_generate = weekly.generate_model_reply
        original_post = weekly._post_worker_json
        try:
            weekly.generate_model_reply = lambda _payload, _timeout: {
                'reply_suppressed': True,
                'reply': '',
                'session_key': weekly.WEEKLY_QQMA_SESSION_KEY,
                'reason': 'submitted_to_qqma_session',
            }
            weekly._post_worker_json = lambda _url, _payload, timeout_seconds=20: {'outputs': [{
                'id': 'out-1',
                'text': json.dumps({
                    'is_valid': True,
                    'screenshot_kind': 'weekly_task_progress',
                    'visible_evidence': ['军团任务', '奖励进度 7/10'],
                    'subgroup': 'HHC-A',
                    'progress': '7/10',
                    'completed_rewards': 7,
                    'total_rewards': 10,
                    'top_contributors': [{'rank': 1, 'name': 'Ace', 'score': '88'}],
                    'confidence': 0.9,
                    'reason': '',
                }, ensure_ascii=False),
                'timestamp_ms': 1,
            }]}
            result = weekly.validate_weekly_report_image(str(image), raw_text='A团进度', subgroup_hint='HHC-A')
        finally:
            weekly.generate_model_reply = original_generate
            weekly._post_worker_json = original_post
        assert result['is_valid'] is True
        assert result['detected_progress'] == '7/10'
        assert result['subgroup_from_image'] == 'HHC-A'
        assert result['ranking_members'][0]['name'] == 'Ace'


def test_store_item_uses_qqma_subgroup_when_text_lacks_subgroup():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_generate = weekly.generate_model_reply
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly.generate_model_reply = lambda _payload, _timeout: {'reply': json.dumps({
                'is_valid': True,
                    'screenshot_kind': 'weekly_task_progress',
                    'visible_evidence': ['军团任务', '奖励进度 7/10'],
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
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert item['subgroup'] == 'HHC-C'
        assert item['subgroup_source'] == 'qqma_image_parse'
        assert item['image_validation']['detected_progress'] == '10/10'
        assert item['image_validation']['ranking_members'][0]['name'] == 'Ace'


def test_store_item_upgrades_broad_hhc_to_specific_qqma_subgroup():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_generate = weekly.generate_model_reply
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly.generate_model_reply = lambda _payload, _timeout: {'reply': json.dumps({
                'is_valid': True,
                    'screenshot_kind': 'weekly_task_progress',
                    'visible_evidence': ['军团任务', '奖励进度 7/10'],
                'subgroup': 'HHC-B',
                'progress': '7/10',
                'completed_rewards': 7,
                'total_rewards': 10,
                'top_contributors': [{'rank': 1, 'name': 'Ace', 'score': '99'}],
                'confidence': 0.95,
                'reason': '',
            }, ensure_ascii=False)}
            item = weekly._store_item({
                'group_id': '111840729',
                'user_id': '534612161',
                'message_id': 'weekly-broad-hhc-msg',
                'content': 'HHC进度',
                'raw_text': 'HHC进度',
                'media': {'images': [{'path': str(source)}]},
                'message_segments': [],
            })
        finally:
            weekly.STATE_BASE = original_state
            weekly._is_report_group = original_is_report
            weekly.current_week_id = original_week
            weekly.generate_model_reply = original_generate
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert item['subgroup'] == 'HHC-B'
        assert item['subgroup_source'] == 'text+qqma_image_parse'
        assert item['image_validation']['subgroup_from_image'] == 'HHC-B'


def test_direct_subgroup_missing_image_mentions_requested_subgroup():
    original_is_report = weekly._is_report_group
    try:
        weekly._is_report_group = lambda _group_id: True
        result = weekly.try_handle('B团', {
            'group_id': '111840729',
            'user_id': '534612161',
            'message_id': 'weekly-missing-image-msg',
            'content': 'B团',
            'raw_text': '@Alyx B团',
            'media': {'images': []},
            'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
            'has_bot_mention': True,
        })
    finally:
        weekly._is_report_group = original_is_report
    assert result == '请同时发送 HHC-B 进度截图喵。'


def test_weekly_chat_about_weekly_session_does_not_trigger_upload_prompt():
    original_is_report = weekly._is_report_group
    try:
        weekly._is_report_group = lambda _group_id: True
        ctx = {
            'group_id': '111840729',
            'user_id': '534612161',
            'message_id': 'weekly-chat-about-session',
            'content': '负责生成周报的session有读到最新的要求吗',
            'raw_text': '@Alyx 负责生成周报的session有读到最新的要求吗',
            'media': {'images': []},
            'message_segments': [
                {'type': 'at', 'data': {'qq': '2267236706'}},
                {'type': 'text', 'data': {'text': ' 负责生成周报的session有读到最新的要求吗'}},
            ],
            'has_bot_mention': True,
        }
        trigger = weekly.weekly_trigger_check(ctx)
        result = weekly.try_handle(ctx['content'], ctx)
    finally:
        weekly._is_report_group = original_is_report
    assert trigger['mention_ok'] is True
    assert trigger['keyword_ok'] is False
    assert result is None


def test_weekly_embedded_generate_command_does_not_trigger_upload_prompt():
    original_is_report = weekly._is_report_group
    try:
        weekly._is_report_group = lambda _group_id: True
        ctx = {
            'group_id': '111840729',
            'user_id': '534612161',
            'message_id': 'weekly-embedded-generate-command',
            'content': '负责生成周报的session有读到最新的要求吗',
            'raw_text': '@Alyx 负责生成周报的session有读到最新的要求吗',
            'media': {'images': []},
            'message_segments': [
                {'type': 'at', 'data': {'qq': '2267236706'}},
                {'type': 'text', 'data': {'text': ' 负责生成周报的session有读到最新的要求吗'}},
            ],
            'has_bot_mention': True,
        }
        trigger = weekly.weekly_trigger_check(ctx)
        result = weekly.try_handle(ctx['content'], ctx)
    finally:
        weekly._is_report_group = original_is_report
    assert trigger['mention_ok'] is True
    assert trigger['keyword_ok'] is False
    assert result is None


def test_weekly_embedded_upload_command_does_not_trigger_upload_prompt():
    original_is_report = weekly._is_report_group
    try:
        weekly._is_report_group = lambda _group_id: True
        ctx = {
            'group_id': '111840729',
            'user_id': '534612161',
            'message_id': 'weekly-embedded-upload-command',
            'content': '我想问上传本周汇报这个功能怎么用',
            'raw_text': '@Alyx 我想问上传本周汇报这个功能怎么用',
            'media': {'images': []},
            'message_segments': [
                {'type': 'at', 'data': {'qq': '2267236706'}},
                {'type': 'text', 'data': {'text': ' 我想问上传本周汇报这个功能怎么用'}},
            ],
            'has_bot_mention': True,
        }
        trigger = weekly.weekly_trigger_check(ctx)
        result = weekly.try_handle(ctx['content'], ctx)
    finally:
        weekly._is_report_group = original_is_report
    assert trigger['mention_ok'] is True
    assert trigger['keyword_ok'] is False
    assert result is None


def test_weekly_explicit_upload_still_prompts_for_missing_image():
    original_is_report = weekly._is_report_group
    try:
        weekly._is_report_group = lambda _group_id: True
        result = weekly.try_handle('上传本周汇报', {
            'group_id': '111840729',
            'user_id': '534612161',
            'message_id': 'weekly-explicit-upload-missing-image',
            'content': '上传本周汇报',
            'raw_text': '@Alyx 上传本周汇报',
            'media': {'images': []},
            'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
            'has_bot_mention': True,
        })
    finally:
        weekly._is_report_group = original_is_report
    assert result == '请同时发送军团任务进度截图喵。'


def test_weekly_summary_delegates_hot_topic_extraction_to_qqma_group_memory():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        collage = root / 'weekly_report_collage.jpg'
        collage.write_bytes(b'fake collage')
        memory_root = root / 'group_memory'
        memory_root.mkdir()
        (memory_root / 'group_memory_111840729_2026-05-10.md').write_text('- hot event\n', encoding='utf-8')
        (memory_root / 'group_memory_894271601_2026-05-10.md').write_text('- external group hot event\n', encoding='utf-8')
        (memory_root / 'group_memory_469117293_2026-05-10.md').write_text('- cadre group hot event\n', encoding='utf-8')
        original_state = weekly.STATE_BASE
        original_memory_root = weekly.get_qqmanager_group_memory_root
        original_allowed_groups = weekly._weekly_allowed_group_ids
        original_generate = weekly.generate_model_reply
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly.get_qqmanager_group_memory_root = lambda: memory_root
            weekly._weekly_allowed_group_ids = lambda: {'111840729', '894271601', '469117293'}
            captured = {}
            def fake_generate(payload, timeout_seconds):
                captured['payload'] = payload
                captured['timeout_seconds'] = timeout_seconds
                assert payload['task_type'] == 'weekly_report_summary'
                assert 'attachments' not in payload
                assert payload['source_facts'][2]['path'] == str(collage.resolve())
                assert f'weekly_collage_path: {collage.resolve()}' in payload['content']
                assert 'weekly_report_content_schema.json' in payload['content']
                assert '"topics":[{"title":"热点标题"' in payload['content']
                assert '不要依赖标题词统计、关键词堆砌、情绪分数或现成摘要拼接' in payload['content']
                assert '不要只读取 source_group_id 单一群' in payload['content']
                assert '周报标题建议：2026年20周军团周报放送中~' in payload['content']
                assert '动态周报 JSON' in payload['content']
                assert '"二、第一贡献"' not in payload['content']
                assert payload['content'].count('top_contributors') >= 1
                assert f'贡献分数＞{weekly.CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE}过滤' in payload['content']
                assert '第1名3功勋、第2名2功勋、第3名1功勋' in payload['content']
                assert payload['group_memory_context']['path'] == str(memory_root)
                assert payload['group_memory_context']['status'] == 'previous_week_all_weekly_report_group_window'
                assert payload['group_memory_context']['group_ids'] == ['111840729', '469117293', '894271601']
                assert len(payload['group_memory_context']['groups']) == 3
                assert payload['source_facts'][1]['type'] == 'group_memory_topic_request'
                structured = payload['source_facts'][0]['data']
                assert structured['request_type'] == 'weekly_report_dynamic_content_v1'
                assert structured['group_memory_scope'] == 'all_weekly_report_groups'
                assert structured['group_memory_group_ids'] == ['111840729', '469117293', '894271601']
                assert 'hot_events' not in structured
                topic_request = structured['group_memory_topic_request']
                assert topic_request['scope'] == 'previous_week_all_weekly_report_group_memory'
                assert topic_request['scope'] != 'previous_week_group_memory'
                assert topic_request['required'] is True
                assert topic_request['owner'] == 'qqma'
                assert str(memory_root) == topic_request['group_memory_root']
                assert topic_request['group_ids'] == ['111840729', '469117293', '894271601']
                assert len(topic_request['groups']) == 3
                assert len(topic_request['files']) == 3
                assert not all('group_memory_111840729_' in p for p in topic_request['files'])
                return {'reply': json.dumps({
                    'report_text': '本周汇报：各分团进度如下。\n本周话题：群里完成了战术复盘。',
                    'subgroups': [],
                    'hot_events_summary': [{'title': '战术复盘', 'detail': '群内围绕打法做了讨论', 'evidence_date': '2026-05-10'}],
                    'confidence': 0.88,
                    'reason': '',
                }, ensure_ascii=False)}
            weekly.generate_model_reply = fake_generate
            result = weekly._request_qqma_weekly_summary('2026-W20', '111840729', str(collage))
        finally:
            weekly.STATE_BASE = original_state
            weekly.get_qqmanager_group_memory_root = original_memory_root
            weekly._weekly_allowed_group_ids = original_allowed_groups
            weekly.generate_model_reply = original_generate
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert result['ok'] is True
        assert result['summary_text'].startswith('2026年20周军团周报放送中~\n')
        assert '本周话题' in result['summary_text']
        assert captured['timeout_seconds'] == 180


def test_weekly_report_top_contributors_filters_reward_threshold():
    rows = weekly._reward_eligible_top_contributors([
        {'rank': 1, 'name': 'Ace', 'score': '100'},
        {'rank': 2, 'name': 'Bravo', 'score': '99'},
        {'rank': 3, 'name': 'Charlie', 'score': '148分'},
    ])
    assert [(row['name'], row['score']) for row in rows] == [('Ace', 100), ('Charlie', 148)]
    assert all(row['score'] > weekly.CONTRIBUTION_REWARD_MIN_SCORE_EXCLUSIVE for row in rows)


def test_weekly_quote_bubble_layout_anchors_avatar_to_asset_tail():
    left = weekly._weekly_quote_bubble_layout('left', 1200, 1080, 54)
    right = weekly._weekly_quote_bubble_layout('right', 1400, 1080, 54)

    assert left['asset'] == 'quote_bubble_left.png'
    assert right['asset'] == 'quote_bubble_right.png'
    assert left['bubble_box'][0] < right['bubble_box'][0]
    assert left['bubble_box'][2] < right['bubble_box'][2]
    assert left['bubble_box'][3] - left['bubble_box'][1] == weekly._weekly_quote_bubble_height(1080, 54)

    left_tail_x = left['bubble_box'][0] + round(84 * (left['bubble_box'][2] - left['bubble_box'][0]) / 620)
    right_tail_x = right['bubble_box'][0] + round(535 * (right['bubble_box'][2] - right['bubble_box'][0]) / 620)
    left_avatar_center = (left['avatar_box'][0] + left['avatar_box'][2]) // 2
    right_avatar_center = (right['avatar_box'][0] + right['avatar_box'][2]) // 2

    assert abs(left_avatar_center - left_tail_x) <= 1
    assert abs(right_avatar_center - right_tail_x) <= 1
    assert left['avatar_box'][1] >= left['bubble_box'][3] - 32
    assert right['avatar_box'][1] >= right['bubble_box'][3] - 32
    assert left['avatar_box'][1] > left['text_box'][3]
    assert right['avatar_box'][1] > right['text_box'][3]
    assert left['text_box'][0] > left['bubble_box'][0]
    assert right['text_box'][2] < right['bubble_box'][2]



def test_chat_screenshot_with_progress_text_is_rejected_before_cache_write():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'chat.jpg'
        image.write_bytes(b'qq chat screenshot containing bot progress reply')
        original_generate = weekly.generate_model_reply
        try:
            weekly.generate_model_reply = lambda _payload, _timeout: {'reply': json.dumps({
                'is_valid': True,
                'screenshot_kind': 'chat_screenshot',
                'visible_evidence': ['QQ群聊界面', '收到 HHC-M 本周汇报截图喵，进度 0/10'],
                'subgroup': 'HHC-M',
                'progress': '0/10',
                'completed_rewards': 0,
                'total_rewards': 10,
                'top_contributors': [],
                'confidence': 0.9,
                'reason': '',
            }, ensure_ascii=False)}
            result = weekly.validate_weekly_report_image(str(image), raw_text='M团进度', subgroup_hint='HHC-M')
        finally:
            weekly.generate_model_reply = original_generate
        assert result['is_valid'] is False
        assert result['image_validation_status'] == 'qqma_parse_failed'
        assert result['screenshot_kind'] == 'chat_screenshot'
        assert result['reason'] == 'not_weekly_task_screenshot:chat_screenshot'
        assert result['detected_progress'] == '0/10'

def test_weekly_upload_suppresses_early_invalid_reply_when_qqma_parse_pending():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_generate = weekly.generate_model_reply
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly.generate_model_reply = lambda _payload, _timeout: {'reply_suppressed': True, 'reply': '', 'reason': 'no_assistant_reply'}
            result = weekly.try_handle('B团进度', {
                'group_id': '111840729',
                'user_id': '534612161',
                'message_id': 'weekly-pending-msg',
                'content': 'B团进度',
                'raw_text': 'B团进度',
                'media': {'images': [{'path': str(source)}]},
                'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
                'has_bot_mention': True,
            })
        finally:
            meta_path = weekly.metadata_path('2026-W20', '111840729')
            weekly.STATE_BASE = original_state
            weekly._is_report_group = original_is_report
            weekly.current_week_id = original_week
            weekly.generate_model_reply = original_generate
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert result is None
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        item = meta['items'][0]
        assert item['subgroup'] != 'unknown'
        assert item['image_validation']['image_validation_status'] == 'qqma_parse_failed'
        assert item['image_validation']['is_valid'] is False


def test_weekly_upload_rejected_after_report_finalized_without_cache_write():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_generate = weekly.generate_model_reply
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly._save_json(weekly.metadata_path('2026-W20', '111840729'), {
                'week_id': '2026-W20',
                'group_id': '111840729',
                'items': [],
                'finalized_at': '2026-05-18T12:00:00+00:00',
                'finalized_by': '534612161',
            })
            weekly.generate_model_reply = lambda _payload, _timeout: (_ for _ in ()).throw(AssertionError('finalized upload must not invoke QQMA parse'))
            result = weekly.try_handle('B团进度', {
                'group_id': '111840729',
                'user_id': '534612161',
                'message_id': 'weekly-finalized-upload',
                'content': 'B团进度',
                'raw_text': '@Alyx B团进度',
                'media': {'images': [{'path': str(source)}]},
                'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
                'has_bot_mention': True,
            })
            meta = json.loads(weekly.metadata_path('2026-W20', '111840729').read_text(encoding='utf-8'))
        finally:
            weekly.STATE_BASE = original_state
            weekly._is_report_group = original_is_report
            weekly.current_week_id = original_week
            weekly.generate_model_reply = original_generate
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert result == '本周汇报已经生成完成喵，本周任务进度提交已关闭。'
        assert meta['items'] == []


def test_weekly_manual_progress_correction_rejected_after_report_finalized():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly._save_json(weekly.metadata_path('2026-W20', '111840729'), {
                'week_id': '2026-W20',
                'group_id': '111840729',
                'items': [{
                    'submission_id': 'existing',
                    'message_id': 'existing',
                    'subgroup': 'HHC-B',
                    'download_status': 'downloaded',
                    'image_validation': {
                        'is_valid': True,
                        'detected_progress': '7/10',
                        'completed_rewards': 7,
                        'total_rewards': 10,
                    },
                }],
                'finalized_at': '2026-05-18T12:00:00+00:00',
                'finalized_by': '534612161',
            })
            result = weekly.try_handle('修正本周 B团 进度 8/10', {
                'group_id': '111840729',
                'user_id': '534612161',
                'message_id': 'weekly-finalized-correction',
                'content': '修正本周 B团 进度 8/10',
                'raw_text': '修正本周 B团 进度 8/10',
                'media': {'images': []},
                'message_segments': [],
            })
            meta = json.loads(weekly.metadata_path('2026-W20', '111840729').read_text(encoding='utf-8'))
        finally:
            weekly.STATE_BASE = original_state
            weekly._is_report_group = original_is_report
            weekly.current_week_id = original_week
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert result == '本周汇报已经生成完成喵，本周任务进度提交已关闭。'
        assert 'manual_corrections' not in meta['items'][0]


if __name__ == '__main__':
    test_validate_weekly_report_image_delegates_to_qqma_raw_image()
    test_weekly_report_image_parse_waits_for_suppressed_qqma_session_output()
    test_store_item_uses_qqma_subgroup_when_text_lacks_subgroup()
    test_store_item_upgrades_broad_hhc_to_specific_qqma_subgroup()
    test_direct_subgroup_missing_image_mentions_requested_subgroup()
    test_weekly_chat_about_weekly_session_does_not_trigger_upload_prompt()
    test_weekly_embedded_generate_command_does_not_trigger_upload_prompt()
    test_weekly_embedded_upload_command_does_not_trigger_upload_prompt()
    test_weekly_explicit_upload_still_prompts_for_missing_image()
    test_weekly_summary_delegates_hot_topic_extraction_to_qqma_group_memory()
    test_weekly_report_top_contributors_filters_reward_threshold()
    test_weekly_quote_bubble_layout_uses_plugin_asset_aspect_and_tail_anchor()
    test_weekly_quote_text_box_fits_three_lines_inside_plugin_bubble_safe_area()
    test_weekly_quote_bubble_adapts_to_short_and_long_text()
    test_weekly_hero_height_grows_for_long_mini_report_summary()
    test_weekly_quote_bubble_layout_anchors_avatar_to_asset_tail()
    test_chat_screenshot_with_progress_text_is_rejected_before_cache_write()
    test_weekly_upload_suppresses_early_invalid_reply_when_qqma_parse_pending()
    test_weekly_upload_rejected_after_report_finalized_without_cache_write()
    test_weekly_manual_progress_correction_rejected_after_report_finalized()
    print('OK: weekly report raw-image QQMA workflow verified')
