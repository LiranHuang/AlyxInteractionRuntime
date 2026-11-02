from pathlib import Path
from datetime import datetime
import inspect
import json
import os
import tempfile
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw

_TEST_ENV = tempfile.TemporaryDirectory(prefix='weekly-report-air-mcp-')
_RUNTIME_ROOT = Path(_TEST_ENV.name)
(_RUNTIME_ROOT / 'alyx-runtime.runtime-config.yaml').write_text('safe_root: .\nacl: {allowed_groups: []}\nagent_runtime: {active_agent_id: qqmanageragent}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'alyx-runtime.bridge.yaml').write_text('trigger: {self_id: ""}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'snowluma.yaml').write_text('snowluma: {}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'plugins.yaml').write_text('plugins: []\n', encoding='utf-8')
(_RUNTIME_ROOT / 'openclaw.json').write_text('{}\n', encoding='utf-8')
(_RUNTIME_ROOT / 'openclaw').write_text('', encoding='utf-8')
os.environ.update({
    'ALYX_RUNTIME_ROOT': str(_RUNTIME_ROOT),
    'OPENCLAW_CONFIG_PATH': str(_RUNTIME_ROOT / 'openclaw.json'),
    'OPENCLAW_BIN': str(_RUNTIME_ROOT / 'openclaw'),
})

from alyx_plugin_sdk import FrameworkBridge, PluginContext
from alyx_interaction_runtime.app.air_model_request import build_model_request
from plugins.weekly_legion_report import runtime as weekly
from plugins.weekly_legion_report.plugin import WEEKLY_MODEL_OUTPUT_OPERATION, WeeklyLegionReportPlugin


def _framework_bridge(*, air_submitter=None, group_reply_sender=None, group_text_sender=None) -> FrameworkBridge:
    return FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=Path.cwd(), service_root=Path.cwd(),
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=group_text_sender or (lambda *_args, **_kwargs: {}),
        mark_group_essence=lambda _message_id: {},
        air_model_task_submitter=air_submitter,
        group_reply_sender=group_reply_sender,
    )


def test_weekly_analyzer_uses_stable_air_business_session():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_state = weekly.STATE_BASE
        original_bridge = weekly._FRAMEWORK_BRIDGE
        submitted = []
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._write_generation_status('111840729', '2026-W35', {
                'group_id': '111840729', 'week_id': '2026-W35',
                'status': 'running', 'analyzer_run_id': 'run-1',
                'analyzer_fingerprint': 'fingerprint-1',
            })
            weekly.configure_framework_bridge(_framework_bridge(
                air_submitter=lambda payload, scene, user_id, group_id, message_id, session_id: submitted.append({
                    'payload': payload, 'scene': scene, 'user_id': user_id,
                    'group_id': group_id, 'message_id': message_id, 'session_id': session_id,
                }) or {'task_id': 'task-1', 'session_id': session_id},
            ))
            result = weekly._queue_weekly_analyzer_section(
                section='topics', week_id='2026-W35', group_id='111840729',
                structured={}, memory_window={}, base_context='context', previous_sections={},
                fingerprint='fingerprint-1', run_id='run-1', collage_path_value='',
                requested_by='owner', trigger_reason='manual',
            )
        finally:
            weekly.STATE_BASE = original_state
            weekly.configure_framework_bridge(original_bridge)

    assert result['status'] == 'queued'
    assert submitted[0]['session_id'] == 'business:weekly-report:111840729:2026-W35'
    payload = submitted[0]['payload']
    assert payload['task_type'] == 'weekly_report_topics_analyzer'
    assert payload['plugin_completion']['operation'] == weekly.WEEKLY_ANALYZER_COMPLETION_OPERATION
    assert 'persistent_session_key' not in payload
    assert 'debug_backend' not in payload


def test_weekly_analyzer_rejects_foreign_air_task_completion():
    original_state = weekly.STATE_BASE
    try:
        weekly._write_generation_status('111840729', '2026-W36', {
            'group_id': '111840729',
            'week_id': '2026-W36',
            'status': 'waiting_model',
            'analyzer_run_id': 'run-foreign-check',
            'analyzer_fingerprint': 'fingerprint-foreign-check',
            'analyzer_pending_section': 'topics',
            'analyzer_pending_marker': 'run-foreign-check:topics:fingerprint-fore',
            'analyzer_pending_task_id': 'task-owned',
        })
        outcome = weekly.complete_weekly_analyzer_section({
            'operation': weekly.WEEKLY_ANALYZER_COMPLETION_OPERATION,
            'group_id': '111840729',
            'week_id': '2026-W36',
            'section': 'topics',
            'fingerprint': 'fingerprint-foreign-check',
            'run_id': 'run-foreign-check',
            'request_marker': 'run-foreign-check:topics:fingerprint-fore',
            'task_id': 'task-foreign',
        }, json.dumps({'section': 'topics', 'topics': []}, ensure_ascii=False))
        status = weekly._read_generation_status('111840729', '2026-W36')
    finally:
        weekly.STATE_BASE = original_state

    assert outcome['status'] == 'stale_completion'
    assert status['analyzer_pending_task_id'] == 'task-owned'
    assert 'analyzer_sections' not in status


def test_weekly_async_generation_does_not_duplicate_pending_or_ready_air_run():
    with tempfile.TemporaryDirectory() as td:
        original_state = weekly.STATE_BASE
        try:
            weekly.STATE_BASE = Path(td) / 'state'
            week_id = weekly.current_week_id()
            for state_name in ('waiting_model', 'ready_delivery'):
                weekly._write_generation_status('111840729', week_id, {
                    'group_id': '111840729',
                    'week_id': week_id,
                    'status': state_name,
                    'analyzer_run_id': 'run-1',
                })
                started, reason = weekly._start_async_generation(
                    '111840729', 'owner', 'manual',
                )
                assert started is False
                assert reason == 'already_running'
        finally:
            weekly.STATE_BASE = original_state


def test_x7_task_round_text_is_not_normalized_as_reward_progress():
    progress, completed, total, status = weekly._normalize_progress_value('2/7', 2, 7)

    assert progress == ''
    assert completed is None
    assert total == 10
    assert status == 'unknown'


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


def test_parse_qqma_weekly_json_unwraps_persistent_reply_json():
    wrapped = json.dumps({
        'user_id': '534612161',
        'reply': json.dumps({
            'high_energy_quotes': [{
                'speaker': '群友A',
                'quote': '草了这波打法也太离谱了？！',
                'alyx_comment': '这句太有画面了。',
                'date': '2026-05-10',
            }],
            'confidence': 0.86,
        }, ensure_ascii=False),
    }, ensure_ascii=False)

    parsed = weekly._parse_qqma_weekly_json(wrapped)
    content = weekly._normalize_weekly_dynamic_content({
        'schema_version': 'weekly_report_content_v1',
        'week_id': '2026-W20',
        'high_energy_quotes': parsed['high_energy_quotes'],
    }, {}, '2026-W20')

    assert list(parsed) == ['high_energy_quotes', 'confidence']
    assert content['high_energy_quotes'][0]['text'] == '草了这波打法也太离谱了？！'
    assert content['high_energy_quotes'][0]['comment'] == '这句太有画面了。'


def test_weekly_quote_comment_strips_renderer_owned_alyx_prefix():
    content = weekly._normalize_weekly_dynamic_content({
        'schema_version': 'weekly_report_content_v1',
        'week_id': '2026-W20',
        'high_energy_quotes': [{
            'speaker': '群友A',
            'text': '你黑你的枪，我送我的马不行吗？',
            'comment': '🤣👉 Alyx猫娘锐评：黑枪和送马都要自由市场，本喵看了都哈气。',
            'date': '2026-05-10',
        }],
    }, {}, '2026-W20')

    assert content['high_energy_quotes'][0]['comment'] == '黑枪和送马都要自由市场，本喵看了都哈气。'


def test_weekly_image_parse_queues_air_mcp_task_after_submission_is_persisted():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image = root / 'weekly.jpg'
        image.write_bytes(b'not-a-real-image-but-qqma-gets-the-raw-file')
        calls = []
        original_state = weekly.STATE_BASE
        original_bridge = weekly._FRAMEWORK_BRIDGE
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._save_json(weekly.metadata_path('2026-W20', '111840729'), {
                'week_id': '2026-W20',
                'group_id': '111840729',
                'items': [{
                    'submission_id': 'sub-1',
                    'message_id': 'msg-1',
                    'subgroup': 'HHC-B',
                    'subgroup_source': 'text',
                    'raw_text': 'B团本周汇报',
                    'image_path': str(image),
                    'download_status': 'downloaded',
                    'image_validation': {'image_validation_status': 'qqma_parse_failed', 'air_task_status': 'needs_queue'},
                }],
            })

            def submit(payload, scene, user_id, group_id, message_id, session_id):
                persisted = json.loads(weekly.metadata_path('2026-W20', '111840729').read_text(encoding='utf-8'))
                assert persisted['items'][0]['submission_id'] == 'sub-1'
                calls.append((payload, scene, user_id, group_id, message_id, session_id))
                assert payload['task_type'] == 'weekly_report_image_parse'
                assert 'persistent_session_key' not in payload
                assert 'debug_backend' not in payload
                assert 'attachments' not in payload
                assert payload['source_facts'] == [{
                    'type': 'qq_chat_image_path',
                    'path': str(image.resolve()),
                    'name': image.name,
                    'media_ref': 'weekly_report:2026-W20:sub-1',
                }]
                assert str(image.resolve()) not in payload['content']
                assert 'AIR 不裁图、不增强、不做 OCR 预识别' in payload['content']
                assert '上传原图附件' in payload['content']
                assert '只提取三个结果：军团、进度、贡献排行' in payload['content']
                assert '优先识别图片中明确的 x/10' in payload['content']
                assert '绝对不能把 x/7 的分子识别为进度' in payload['content']
                assert '只有图片里没有可靠的 x/10 时' in payload['content']
                assert '最顶部横向奖励条' in payload['content']
                assert '绿色连线、边框、光效或背景延伸不算完成格' in payload['content']
                assert '只返回严格 JSON' in payload['content']
                assert 'is_valid' not in payload['content']
                assert 'screenshot_kind' not in payload['content']
                assert 'visible_evidence' not in payload['content']
                assert payload['plugin_completion']['operation'] == weekly.WEEKLY_IMAGE_COMPLETION_OPERATION
                assert payload['plugin_completion']['submission_id'] == 'sub-1'
                model_request = build_model_request(payload)
                assert model_request['contract'] == 'air-model-request.v1'
                assert model_request['content'][1]['type'] == 'image'
                assert model_request['content'][1]['name'] == image.name
                assert model_request['content'][1]['data']
                assert scene == 'group'
                assert user_id == 'system:weekly_legion_report'
                assert group_id == '111840729'
                assert session_id == 'business:weekly-report-image:111840729'
                return {'task_id': 'task-1', 'session_id': session_id}

            weekly.configure_framework_bridge(_framework_bridge(air_submitter=submit))
            result = weekly._queue_weekly_image_parse('111840729', '2026-W20', 'sub-1')
            meta = json.loads(weekly.metadata_path('2026-W20', '111840729').read_text(encoding='utf-8'))
        finally:
            weekly.STATE_BASE = original_state
            weekly.configure_framework_bridge(original_bridge)
        assert calls
        assert result == {'status': 'queued', 'task_id': 'task-1', 'session_id': 'business:weekly-report-image:111840729'}
        validation = meta['items'][0]['image_validation']
        assert validation['image_validation_status'] == 'air_mcp_pending'
        assert validation['reason'] == 'air_mcp_pending'
        assert validation['air_task_status'] == 'queued'
        assert validation['air_task_id'] == 'task-1'


def test_weekly_image_parse_pending_ack_does_not_claim_recognition_failure():
    original_feature = weekly.is_feature_enabled
    original_deputy = weekly.is_deputy_or_above
    original_processed = weekly._is_processed_message
    original_mark = weekly._mark_processed_message
    original_store = weekly._store_item
    try:
        weekly.is_feature_enabled = lambda _group_id, _feature: True
        weekly.is_deputy_or_above = lambda _user_id: True
        weekly._is_processed_message = lambda _message_id: False
        weekly._mark_processed_message = lambda _message_id, _group_id: None
        def pending_item(ctx):
            return {
                'submission_id': weekly._submission_id(ctx),
                'subgroup': 'HHC-L',
                'download_status': 'downloaded',
                'image_validation': {
                    'is_valid': False,
                    'image_validation_status': 'air_mcp_pending',
                    'reason': 'air_mcp_pending',
                    'air_task_status': 'queued',
                },
            }

        weekly._store_item = pending_item
        reply = weekly.try_handle('L团进度', {
            'scene': 'group',
            'group_id': '469117293',
            'user_id': '534612161',
            'content': 'L团进度',
            'raw_text': '@Alyx L团进度',
            'has_bot_mention': True,
            'message_id': 'msg-pending',
            'media': {'images': [{'file_id': 'img-pending'}]},
            'message_segments': [
                {'type': 'at', 'data': {'qq': '2267236706'}},
                {'type': 'image', 'data': {'file_id': 'img-pending'}},
            ],
        })
    finally:
        weekly.is_feature_enabled = original_feature
        weekly.is_deputy_or_above = original_deputy
        weekly._is_processed_message = original_processed
        weekly._mark_processed_message = original_mark
        weekly._store_item = original_store

    assert reply == '收到 HHC-L 本周汇报截图喵，正在识别进度；完成后会自动回送结果。'
    assert '还没能可靠识别' not in reply


def test_weekly_image_parse_completion_adopts_same_submission_and_returns_notice():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image = root / 'weekly.png'
        image.write_bytes(b'fake-weekly-image')
        original_state = weekly.STATE_BASE
        original_bridge = weekly._FRAMEWORK_BRIDGE
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._save_json(weekly.metadata_path('2026-W20', '111840729'), {
                'week_id': '2026-W20',
                'group_id': '111840729',
                'items': [{
                    'submission_id': 'sub-1',
                    'message_id': 'msg-1',
                    'subgroup': 'unknown',
                    'subgroup_source': 'unknown',
                    'image_path': str(image),
                    'download_status': 'downloaded',
                    'image_validation': {
                        'image_validation_status': 'qqma_parse_failed',
                        'air_task_status': 'queued',
                        'request_marker': 'marker-1',
                    },
                }],
            })
            weekly.configure_framework_bridge(_framework_bridge())
            completion = {
                'operation': weekly.WEEKLY_IMAGE_COMPLETION_OPERATION,
                'group_id': '111840729',
                'week_id': '2026-W20',
                'submission_id': 'sub-1',
                'image_path': str(image),
                'request_marker': 'marker-1',
            }
            raw_output = json.dumps({
                '军团': 'L团',
                '进度': '3/10',
                '贡献排行': [{'名次': 1, '玩家': 'Ace', '贡献': '88'}],
            }, ensure_ascii=False)
            result = weekly.complete_weekly_image_parse(completion, raw_output)
            duplicate = weekly.complete_weekly_image_parse(completion, raw_output)
            meta = json.loads(weekly.metadata_path('2026-W20', '111840729').read_text(encoding='utf-8'))
        finally:
            weekly.STATE_BASE = original_state
            weekly.configure_framework_bridge(original_bridge)

        assert result['status'] == 'validated'
        assert result['reply_text'] == '复验完成喵：HHC-L 本周汇报截图已识别为 3/10。'
        assert duplicate == {'status': 'already_completed', 'reply_text': result['reply_text']}
        assert result['progress'] == '3/10'
        item = meta['items'][0]
        assert item['subgroup'] == 'HHC-L'
        assert item['image_validation']['air_task_status'] == 'completed'
        assert item['image_validation']['ranking_members'][0]['name'] == 'Ace'
        assert item['image_validation_cache']['air_mcp_completed'] is True


def test_weekly_image_parse_completion_preserves_known_specific_subgroup():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        image = root / 'weekly.png'
        image.write_bytes(b'fake-weekly-image')
        original_state = weekly.STATE_BASE
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._save_json(weekly.metadata_path('2026-W20', '469117293'), {
                'week_id': '2026-W20',
                'group_id': '469117293',
                'items': [{
                    'submission_id': 'sub-l',
                    'message_id': 'msg-l',
                    'subgroup': 'HHC-L',
                    'subgroup_source': 'text',
                    'image_path': str(image),
                    'download_status': 'downloaded',
                    'image_validation': {
                        'image_validation_status': 'air_mcp_pending',
                        'air_task_status': 'queued',
                        'request_marker': 'marker-l',
                    },
                }],
            })
            result = weekly.complete_weekly_image_parse({
                'operation': weekly.WEEKLY_IMAGE_COMPLETION_OPERATION,
                'group_id': '469117293',
                'week_id': '2026-W20',
                'submission_id': 'sub-l',
                'image_path': str(image),
                'request_marker': 'marker-l',
            }, json.dumps({
                '军团': 'HHC',
                '进度': '9/10',
                '贡献排行': [],
            }, ensure_ascii=False))
        finally:
            weekly.STATE_BASE = original_state

    assert result['status'] == 'validated'
    assert result['subgroup'] == 'HHC-L'
    assert result['reply_text'] == '复验完成喵：HHC-L 本周汇报截图已识别为 9/10。'

def test_weekly_quote_bubble_layout_uses_image2_asset_tail_anchor():
    width = 1080
    margin = 54
    expected_h = weekly._weekly_quote_bubble_height(width, margin)

    left = weekly._weekly_quote_bubble_layout('left', 300, width, margin)
    right = weekly._weekly_quote_bubble_layout('right', 300, width, margin)

    assert left['asset'] == 'quote_bubble_left.png'
    assert right['asset'] == 'quote_bubble_right.png'
    assert left['bubble_box'][3] - left['bubble_box'][1] == expected_h
    assert right['bubble_box'][3] - right['bubble_box'][1] == expected_h
    assert left['avatar_box'][0] < left['text_box'][0]
    assert right['avatar_box'][0] > right['text_box'][2] - 180
    assert left['avatar_box'][1] < left['bubble_box'][3] < left['avatar_box'][3]
    assert right['avatar_box'][1] < right['bubble_box'][3] < right['avatar_box'][3]


def test_weekly_visual_asset_picker_uses_fresh_assets_before_reuse():
    picker = weekly._WeeklyVisualAssetPicker()
    candidates = ['washi_tape_blue.png', 'washi_tape_green.png', 'washi_tape_orange.png']

    picked = [picker.pick('unit:washi', candidates) for _ in range(3)]
    reused = picker.pick('unit:washi', candidates)

    assert len(set(picked)) == 3
    assert reused in candidates


def test_weekly_active_image2_assets_do_not_include_bad_text_slices():
    bad = {
        'commentary_panel_blank.png',
        'weekly_commentary_panel_blank.png',
        'weekly_panel_frame_blank.png',
        'extra_bell_gold.png',
        'extra_cat_ears.png',
        'extra_chip_blue_hash.png',
        'extra_chip_green_hash.png',
        'extra_chip_orange_hash.png',
        'extra_chip_purple_hash.png',
        'extra_chip_yellow_hash.png',
        'extra_crown_gold.png',
        'extra_flag_red.png',
        'extra_label_card_blue.png',
        'extra_label_card_green.png',
        'extra_label_card_orange.png',
        'extra_laurel_green.png',
        'extra_note_card_blue_corner.png',
        'extra_note_card_green_tape.png',
        'extra_note_card_orange_pin.png',
        'extra_note_card_purple_quote.png',
        'extra_note_card_yellow_fold.png',
        'extra_paperclip_green.png',
        'extra_paperclip_red.png',
        'extra_paw_stamp.png',
        'extra_pushpin_blue.png',
        'extra_pushpin_purple.png',
        'extra_pushpin_red.png',
        'extra_red_collar.png',
        'extra_section_label_blank.png',
        'extra_sparkle_orange.png',
        'extra_star_badge.png',
        'extra_target_mark.png',
        'extra_washi_gold.png',
        'extra_washi_lavender.png',
        'extra_washi_mint.png',
        'extra_washi_salmon.png',
        'extra_washi_sky.png',
    }
    manifest = json.loads((weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'manifest.json').read_text(encoding='utf-8'))
    manifest_files = {
        Path(str(item.get('file') or '')).name
        for item in list(manifest.get('assets') or [])
        if isinstance(item, dict)
    }

    assert not any((weekly.WEEKLY_REPORT_ASSET_ROOT / name).exists() for name in bad)
    assert not (manifest_files & bad)


def test_weekly_quote_alyx_emotion_assets_are_manifested_transparent_pngs():
    manifest = json.loads((weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'manifest.json').read_text(encoding='utf-8'))
    manifest_assets = {
        item.get('file'): item
        for item in list(manifest.get('assets') or [])
        if isinstance(item, dict)
    }

    assert len(weekly.WEEKLY_QUOTE_ALYX_EMOTION_ASSETS) == 4
    for name in weekly.WEEKLY_QUOTE_ALYX_EMOTION_ASSETS:
        path = weekly.WEEKLY_REPORT_ASSET_ROOT / name
        manifest_key = f'assets/{name}'
        assert path.exists(), name
        assert manifest_assets[manifest_key]['kind'] == 'alyx_quote_emotion_sticker'
        with Image.open(path) as img:
            assert img.mode == 'RGBA'
            assert img.getchannel('A').getbbox() is not None
            assert min(img.getchannel('A').getextrema()) == 0


def test_weekly_quote_bubble_reserves_space_for_alyx_emotion_sticker():
    canvas = Image.new('RGBA', (1080, 300), (255, 255, 255, 0))
    draw = ImageDraw.Draw(canvas)
    body_font = weekly._weekly_font(23)
    small_font = weekly._weekly_font(20)
    no_comment = weekly._weekly_quote_bubble_layout(
        'left',
        0,
        1080,
        82,
        draw=draw,
        speaker='群友',
        date='2026-07-28',
        text='这一句高能发言足够长，用来撑开普通原话文本宽度。',
        comment='',
        header_font=small_font,
        body_font=body_font,
        comment_font=small_font,
    )
    with_comment = weekly._weekly_quote_bubble_layout(
        'left',
        0,
        1080,
        82,
        draw=draw,
        speaker='群友',
        date='2026-07-28',
        text='这一句高能发言足够长，用来撑开普通原话文本宽度。',
        comment='Alyx 这句点评要带情绪贴图，所以文本排版必须让出贴图空间。',
        header_font=small_font,
        body_font=body_font,
        comment_font=small_font,
    )

    assert with_comment['bubble_box'][3] - with_comment['bubble_box'][1] >= no_comment['bubble_box'][3] - no_comment['bubble_box'][1]
    text_x, _, text_right, _ = with_comment['text_box']
    assert text_right - text_x > weekly.WEEKLY_QUOTE_ALYX_EMOTION_SIZE + weekly.WEEKLY_QUOTE_ALYX_EMOTION_GAP


def test_weekly_renderer_pastes_alyx_emotion_sticker_in_quote_commentary():
    reply = json.dumps({
        'schema_version': 'weekly_report_content_v1',
        'week_id': '2026-W99',
        'title': '高能贴图测试',
        'summary': '验证高能发言点评旁边会贴 Alyx 情绪贴图。',
        'stats': [],
        'subgroups': [],
        'topics': [],
        'member_portraits': [],
        'high_energy_quotes': [
            {
                'user_id': '',
                'speaker': '测试群友',
                'text': '这句发言离谱到 Alyx 都要探头。',
                'comment': '啊？这也能算战术发明，真有你的。',
                'date': '2026-07-28',
                'tone': 'left',
            }
        ],
        'chat_quality_review': {'title': '聊天质量锐评', 'subtitle': '', 'dimensions': [], 'summary': ''},
        'alyx_illustration': {'required': True, 'fresh_each_report': True, 'prompt': '测试', 'placement': 'hero'},
        'confidence': 1.0,
        'reason': 'unit test',
    }, ensure_ascii=False)
    original_paste = weekly._paste_weekly_asset
    pasted: list[str] = []
    try:
        def record_paste(canvas, asset_name, box, *args, **kwargs):
            pasted.append(str(asset_name))
            return original_paste(canvas, asset_name, box, *args, **kwargs)

        weekly._paste_weekly_asset = record_paste
        out = weekly._render_weekly_plugin_template_report('2026-W99', '1072756612', reply, {}, '')
    finally:
        weekly._paste_weekly_asset = original_paste

    assert Path(out).exists()
    assert any(name in weekly.WEEKLY_QUOTE_ALYX_EMOTION_ASSETS for name in pasted)
    assert 'rounded_rectangle' not in inspect.getsource(weekly._draw_weekly_quote_bubble)


def test_weekly_large_card_candidates_exclude_small_note_and_legacy_panel_assets():
    large_card_candidates = set(weekly.WEEKLY_PANEL_ASSETS) | set(weekly.WEEKLY_TOPIC_CARD_ASSETS)
    small_note_assets = set(weekly.WEEKLY_EXTRA_NOTE_CARD_ASSETS)

    assert 'page_panel_frame_blank.png' not in large_card_candidates
    assert not (large_card_candidates & small_note_assets)


def test_weekly_frame_asset_uses_nine_slice_instead_of_whole_image_distortion():
    asset = Image.new('RGBA', (40, 40), (40, 120, 220, 255))
    draw = ImageDraw.Draw(asset)
    draw.rectangle((0, 0, 9, 9), fill=(250, 50, 50, 255))
    draw.rectangle((30, 0, 39, 9), fill=(50, 250, 50, 255))
    draw.rectangle((0, 30, 9, 39), fill=(50, 50, 250, 255))
    draw.rectangle((30, 30, 39, 39), fill=(250, 200, 50, 255))
    canvas = Image.new('RGBA', (160, 120), (0, 0, 0, 0))

    assert weekly._paste_weekly_frame_asset(canvas, asset, (20, 20, 140, 100)) is True
    assert canvas.getpixel((25, 25))[:3] == (250, 50, 50)
    assert canvas.getpixel((135, 25))[:3] == (50, 250, 50)
    assert canvas.getpixel((25, 95))[:3] == (50, 50, 250)
    assert canvas.getpixel((135, 95))[:3] == (250, 200, 50)
    assert canvas.getpixel((80, 60))[:3] == (40, 120, 220)


def test_weekly_quote_text_box_fits_three_lines_inside_plugin_bubble_safe_area():
    probe = Image.new('RGBA', (1080, 500), (255, 255, 255, 0))
    draw = ImageDraw.Draw(probe)
    header_font = weekly._weekly_font(20)
    body_font = weekly._weekly_font(23)
    long_text = '测试文本 ' * 80
    layout = weekly._weekly_quote_bubble_layout(
        'left',
        80,
        1080,
        54,
        draw=draw,
        speaker='LeonYellow',
        date='2026-07-24',
        text=long_text,
        header_font=header_font,
        body_font=body_font,
    )
    text_x, text_y, text_right, text_bottom = layout['text_box']
    quote_bottom = weekly._weekly_wrapped_height(draw, long_text, body_font, text_right - text_x, max_lines=3)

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

    assert short['bubble_box'][2] - short['bubble_box'][0] == long['bubble_box'][2] - long['bubble_box'][0]
    assert short['bubble_box'][3] - short['bubble_box'][1] < long['bubble_box'][3] - long['bubble_box'][1]
    assert short['bubble_box'][3] - short['bubble_box'][1] < weekly._weekly_quote_bubble_height(1080, 54)
    text_x, text_y, text_right, text_bottom = long['text_box']
    text_h = weekly._weekly_wrapped_height(draw, '这是一段明显更长的高能发言，用来验证气泡会随文本扩展，并且三行文本仍然留在安全区域内部。', body_font, text_right - text_x, max_lines=3)
    assert text_y + 34 + text_h <= text_bottom


def test_weekly_quote_bubble_reserves_space_for_alyx_comment():
    probe = Image.new('RGBA', (1080, 500), (255, 255, 255, 0))
    draw = ImageDraw.Draw(probe)
    small_font = weekly._weekly_font(20)
    body_font = weekly._weekly_font(23)
    tiny_font = weekly._weekly_font(18)
    layout = weekly._weekly_quote_bubble_layout(
        'left',
        80,
        1080,
        54,
        draw=draw,
        speaker='群友',
        date='2026-07-24',
        text='这句发言把全群都看沉默了。',
        comment='Alyx评价：离谱但确实是本周最有画面感的一句。',
        header_font=small_font,
        body_font=body_font,
        comment_font=tiny_font,
    )

    text_x, text_y, text_right, text_bottom = layout['text_box']
    body_bottom = text_y + 34 + weekly._weekly_wrapped_height(draw, '这句发言把全群都看沉默了。', body_font, text_right - text_x, max_lines=3)
    comment_h = weekly._weekly_wrapped_height(draw, 'Alyx评价：离谱但确实是本周最有画面感的一句。', tiny_font, text_right - text_x, max_lines=2)
    assert body_bottom + 8 + comment_h <= text_bottom
    assert layout['bubble_box'][3] - layout['bubble_box'][1] > 156


def test_weekly_quote_text_block_is_vertically_centered_in_bubble_safe_area():
    probe = Image.new('RGBA', (1080, 500), (255, 255, 255, 0))
    draw = ImageDraw.Draw(probe)
    small_font = weekly._weekly_font(20)
    body_font = weekly._weekly_font(23)
    tiny_font = weekly._weekly_font(18)
    layout = weekly._weekly_quote_bubble_layout(
        'right',
        80,
        1080,
        54,
        draw=draw,
        speaker='群友',
        date='2026-07-28',
        text='短句也不能贴在气泡上沿。',
        comment='这句点评也要跟着居中。',
        header_font=small_font,
        body_font=body_font,
        comment_font=tiny_font,
    )

    text_x, text_y, text_right, text_bottom = layout['text_box']
    bubble_top = layout['bubble_box'][1]
    bubble_bottom = layout['bubble_box'][3]
    body_h = weekly._weekly_wrapped_height(draw, '短句也不能贴在气泡上沿。', body_font, text_right - text_x, max_lines=3)
    comment_x = text_x + weekly.WEEKLY_QUOTE_ALYX_EMOTION_SIZE + weekly.WEEKLY_QUOTE_ALYX_EMOTION_GAP
    comment_h = weekly._weekly_wrapped_height(draw, '这句点评也要跟着居中。', tiny_font, text_right - comment_x, max_lines=2)
    content_bottom = text_y + 34 + body_h + max(6 + weekly.WEEKLY_QUOTE_ALYX_EMOTION_SIZE, 10 + comment_h)
    top_slack = text_y - (bubble_top + 28)
    bottom_slack = text_bottom - content_bottom

    assert top_slack > 0
    assert abs(top_slack - bottom_slack) <= 2
    assert content_bottom <= bubble_bottom - 30


def test_weekly_quote_section_forces_alternating_sides_even_when_payload_tone_repeats():
    probe = Image.new('RGBA', (1080, 500), (255, 255, 255, 0))
    draw = ImageDraw.Draw(probe)
    sections = weekly._weekly_dynamic_section_heights(
        draw,
        width=1080,
        margin=54,
        section_gap=28,
        stats=[],
        subgroups=[],
        topics=[],
        portraits=[],
        quotes=[
            {'tone': 'left', 'speaker': 'A', 'text': '第一条'},
            {'tone': 'left', 'speaker': 'B', 'text': '第二条'},
            {'tone': 'left', 'speaker': 'C', 'text': '第三条'},
        ],
        chat_quality_review={},
        alyx_image_path='',
    )
    quote_section = next(section for section in sections if section['key'] == 'quotes')
    left = weekly._weekly_quote_bubble_layout('left', 0, 1080, 54)
    right = weekly._weekly_quote_bubble_layout('right', 0, 1080, 54)

    assert left['bubble_box'][0] < right['bubble_box'][0]
    assert quote_section['count'] == 3
    assert Path(weekly.__file__).read_text(encoding='utf-8').count("tone = 'right' if idx % 2 else 'left'") >= 2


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
        chat_quality_review={},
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
        chat_quality_review={},
        alyx_image_path='/tmp/alyx.png',
        hero_title='本周军团小报',
        hero_summary='2026-07-20 至 2026-07-26 的上周素材：分团周任务截图从 W30 干部记录转为活跃、群内内容覆盖主线、干部群和周报制作细节，整体需要完整展示。',
        h2_font=h2_font,
        body_font=body_font,
    )[0]

    assert long['height'] > short['height']


def test_weekly_hero_section_does_not_double_count_title_header_height():
    source = Path(weekly.__file__).read_text(encoding='utf-8')

    assert 'y += title_box_h - 104 + section_gap' in source
    assert 'y += title_box_h + section_gap' not in source


def test_weekly_image_output_postprocessor_suppresses_raw_model_json():
    state = {'reply': '{"军团":"HHC-A"}', 'metadata': {}, 'audit_events': [], 'media': []}
    called = []
    original_complete = weekly.complete_weekly_image_parse
    try:
        weekly.complete_weekly_image_parse = lambda completion, raw_output: called.append((completion, raw_output)) or {
            'status': 'validated',
            'reply_text': '复验完成喵：HHC-A 本周汇报截图已识别为 7/10。',
        }
        result = WeeklyLegionReportPlugin().on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': WEEKLY_MODEL_OUTPUT_OPERATION,
            '_alyx_internal_payload': {
                'state': state,
                'context': {
                    'task_type': 'weekly_report_image_parse',
                    'raw_output_text': '{"军团":"HHC-A","进度":"7/10","贡献排行":[]}',
                    'turn_context': {'plugin_completion': {'operation': weekly.WEEKLY_IMAGE_COMPLETION_OPERATION}},
                },
            },
        })).to_legacy()
    finally:
        weekly.complete_weekly_image_parse = original_complete

    assert called
    assert state['reply'] == '复验完成喵：HHC-A 本周汇报截图已识别为 7/10。'
    assert state['metadata']['air_output_disposition'] == 'handled'
    assert state['audit_events'][-1]['payload']['status'] == 'validated'
    assert result['decision']['state'] is state


def test_weekly_analyzer_output_postprocessor_returns_final_media_through_air():
    state = {'reply': '{"section":"alyx_illustration"}', 'metadata': {}, 'audit_events': [], 'media': []}
    called = []
    original_complete = weekly.complete_weekly_analyzer_section
    try:
        weekly.complete_weekly_analyzer_section = lambda completion, raw_output: called.append((completion, raw_output)) or {
            'status': 'ready_delivery',
            'reply_text': '本周汇报完成喵。',
            'media': ['/state/final_report.png'],
        }
        result = WeeklyLegionReportPlugin().on_message(PluginContext(content='', extras={
            '_alyx_internal_operation': WEEKLY_MODEL_OUTPUT_OPERATION,
            '_alyx_internal_payload': {
                'state': state,
                'context': {
                    'task_type': 'weekly_report_alyx_illustration_analyzer',
                    'raw_output_text': '{"section":"alyx_illustration"}',
                    'turn_context': {
                        'plugin_completion': {'operation': weekly.WEEKLY_ANALYZER_COMPLETION_OPERATION},
                        'model_final_correlation': {'task_id': 'task-final'},
                    },
                },
            },
        })).to_legacy()
    finally:
        weekly.complete_weekly_analyzer_section = original_complete

    assert called[0][0]['task_id'] == 'task-final'
    assert state['reply'] == '本周汇报完成喵。'
    assert state['media'] == ['/state/final_report.png']
    assert state['metadata']['air_output_disposition'] == 'handled'
    assert result['decision']['state'] is state

def test_weekly_analyzer_completion_queues_next_section_without_visible_reply():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_state = weekly.STATE_BASE
        original_bridge = weekly._FRAMEWORK_BRIDGE
        original_context = weekly._weekly_analyzer_context
        submitted = []
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._weekly_analyzer_context = lambda _week, _group: {
                'structured': {}, 'memory_window': {}, 'report_title': '周报',
                'base_context': 'context', 'fingerprint': 'fingerprint-1',
            }
            weekly._write_generation_status('111840729', '2026-W31', {
                'group_id': '111840729', 'week_id': '2026-W31', 'status': 'waiting_model',
                'analyzer_run_id': 'run-1', 'analyzer_fingerprint': 'fingerprint-1',
                'analyzer_pending_section': 'topics',
                'analyzer_pending_marker': 'run-1:topics:fingerprint-1',
                'analyzer_pending_task_id': 'task-topics',
            })
            weekly.configure_framework_bridge(_framework_bridge(
                air_submitter=lambda payload, _scene, _user, _group, _message, session_id: submitted.append(payload) or {
                    'task_id': 'task-quotes', 'session_id': session_id,
                },
            ))
            outcome = weekly.complete_weekly_analyzer_section({
                'operation': weekly.WEEKLY_ANALYZER_COMPLETION_OPERATION,
                'group_id': '111840729', 'week_id': '2026-W31', 'section': 'topics',
                'fingerprint': 'fingerprint-1', 'run_id': 'run-1',
                'request_marker': 'run-1:topics:fingerprint-1', 'task_id': 'task-topics',
            }, json.dumps({'section': 'topics', 'topics': [{'title': '战术', 'summary': '完成复盘'}]}, ensure_ascii=False))
        finally:
            weekly.STATE_BASE = original_state
            weekly.configure_framework_bridge(original_bridge)
            weekly._weekly_analyzer_context = original_context

    assert outcome == {'status': 'next_queued', 'next_section': 'high_energy_quotes', 'reply_text': '', 'media': []}
    assert submitted[0]['task_type'] == 'weekly_report_high_energy_quotes_analyzer'


def test_store_item_uses_qqma_subgroup_when_text_lacks_subgroup():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_bridge = weekly._FRAMEWORK_BRIDGE
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            completion = {}
            weekly.configure_framework_bridge(_framework_bridge(
                air_submitter=lambda payload, _scene, _user_id, _group_id, _message_id, session_id: completion.update(payload['plugin_completion']) or {'task_id': 'task-c', 'session_id': session_id},
                group_text_sender=lambda *_args, **_kwargs: {'success': True},
            ))
            item = weekly._store_item({
                'group_id': '111840729',
                'user_id': '534612161',
                'message_id': 'weekly-test-msg',
                'content': '本周汇报',
                'raw_text': '本周汇报',
                'media': {'images': [{'path': str(source)}]},
                'message_segments': [],
            })
            weekly.complete_weekly_image_parse(completion, json.dumps({
                '军团': 'HHC-C',
                '进度': '10/10',
                '贡献排行': [{'名次': 1, '玩家': 'Ace', '贡献': '99'}],
            }, ensure_ascii=False))
            item = json.loads(weekly.metadata_path('2026-W20', '111840729').read_text(encoding='utf-8'))['items'][0]
        finally:
            weekly.STATE_BASE = original_state
            weekly._is_report_group = original_is_report
            weekly.current_week_id = original_week
            weekly.configure_framework_bridge(original_bridge)
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert item['subgroup'] == 'HHC-C'
        assert item['subgroup_source'] == 'air_mcp_image_parse'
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
        original_bridge = weekly._FRAMEWORK_BRIDGE
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            completion = {}
            weekly.configure_framework_bridge(_framework_bridge(
                air_submitter=lambda payload, _scene, _user_id, _group_id, _message_id, session_id: completion.update(payload['plugin_completion']) or {'task_id': 'task-b', 'session_id': session_id},
                group_text_sender=lambda *_args, **_kwargs: {'success': True},
            ))
            weekly._store_item({
                'group_id': '111840729',
                'user_id': '534612161',
                'message_id': 'weekly-broad-hhc-msg',
                'content': 'HHC进度',
                'raw_text': 'HHC进度',
                'media': {'images': [{'path': str(source)}]},
                'message_segments': [],
            })
            weekly.complete_weekly_image_parse(completion, json.dumps({
                '军团': 'HHC-B',
                '进度': '7/10',
                '贡献排行': [{'名次': 1, '玩家': 'Ace', '贡献': '99'}],
            }, ensure_ascii=False))
            item = json.loads(weekly.metadata_path('2026-W20', '111840729').read_text(encoding='utf-8'))['items'][0]
        finally:
            weekly.STATE_BASE = original_state
            weekly._is_report_group = original_is_report
            weekly.current_week_id = original_week
            weekly.configure_framework_bridge(original_bridge)
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert item['subgroup'] == 'HHC-B'
        assert item['subgroup_source'] == 'text+air_mcp_image_parse'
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


def test_weekly_analyzer_has_no_backend_specific_model_pin():
    source = Path(weekly.__file__).read_text(encoding='utf-8')

    assert '_ensure_weekly_qqma_session_model' not in source
    assert 'persistent_session_key' not in source
    assert 'generate_model_reply' not in source


def test_weekly_summary_chains_all_sections_through_one_air_session_and_finalizes_after_delivery():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        memory_root = root / 'group_memory'
        memory_root.mkdir()
        (memory_root / 'group_memory_111840729_2026-05-10.md').write_text('- 战术复盘\\n', encoding='utf-8')
        collage = root / 'weekly_report_collage.jpg'
        collage.write_bytes(b'collage')
        original_state = weekly.STATE_BASE
        original_memory_root = weekly.get_qqmanager_group_memory_root
        original_allowed_groups = weekly._weekly_allowed_group_ids
        original_bridge = weekly._FRAMEWORK_BRIDGE
        original_render = weekly._render_weekly_dynamic_report
        submitted = []
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.get_qqmanager_group_memory_root = lambda: memory_root
            weekly._weekly_allowed_group_ids = lambda: {'111840729'}

            def submit(payload, scene, user_id, group_id, message_id, session_id):
                task_id = f'task-{len(submitted) + 1}'
                submitted.append({
                    'task_id': task_id, 'payload': payload, 'scene': scene,
                    'user_id': user_id, 'group_id': group_id,
                    'message_id': message_id, 'session_id': session_id,
                })
                return {'task_id': task_id, 'session_id': session_id}

            def render(week_id, group_id, reply, structured, collage_path):
                assert week_id == '2026-W20'
                assert group_id == '1072756612'
                assert json.loads(reply)['schema_version'] == 'weekly_report_content_v1'
                assert collage_path == str(collage)
                output = weekly.week_dir(week_id, group_id) / 'final_report.png'
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_bytes(b'final-report')
                (output.parent / 'final_report.content.json').write_text(reply, encoding='utf-8')
                return str(output)

            weekly.configure_framework_bridge(_framework_bridge(air_submitter=submit))
            weekly._render_weekly_dynamic_report = render
            weekly._write_generation_status('1072756612', '2026-W20', {
                'group_id': '1072756612', 'week_id': '2026-W20', 'status': 'running',
                'analyzer_run_id': 'run-1', 'requested_by': '534612161',
                'trigger_reason': 'manual', 'started_at': '2026-05-11T00:00:00+00:00',
            })
            queued = weekly._queue_qqma_weekly_summary(
                '2026-W20', '1072756612', str(collage),
                requested_by='534612161', trigger_reason='manual',
            )
            assert queued['pending'] is True

            replies = {
                'topics': {'section': 'topics', 'topics': [{'title': '战术复盘', 'summary': '群里完成了战术复盘。'}], 'summary': '有热点'},
                'high_energy_quotes': {'section': 'high_energy_quotes', 'high_energy_quotes': [{'speaker': '群友', 'text': '这把得复盘', 'date': '2026-05-10'}]},
                'member_portraits': {'section': 'member_portraits', 'member_portraits': [{'user_id': '123', 'name': '群友', 'tags': ['复盘'], 'summary': '经常把讨论拉回实战。'}]},
                'chat_quality_review': {'section': 'chat_quality_review', 'chat_quality_review': {'title': '聊天质量锐评', 'summary': '有料', 'dimensions': [{'name': '复盘浓度', 'percentage': 100, 'comment': '信息密度不错。'}]}, 'summary': '有料'},
                'alyx_illustration': {'section': 'alyx_illustration', 'alyx_illustration': {'required': True, 'fresh_each_report': True, 'prompt': 'Alyx 周报插图', 'placement': 'hero'}},
            }
            index = 0
            outcome = {}
            while index < len(submitted):
                item = submitted[index]
                payload = item['payload']
                section = payload['task_type'].removeprefix('weekly_report_').removesuffix('_analyzer')
                completion = dict(payload['plugin_completion'])
                completion['task_id'] = item['task_id']
                outcome = weekly.complete_weekly_analyzer_section(
                    completion, json.dumps(replies[section], ensure_ascii=False),
                )
                index += 1

            status = weekly._read_generation_status('1072756612', '2026-W20')
            finalized = weekly.mark_weekly_report_output_delivered({
                'event_type': 'air.model_output_delivered.v1',
                'payload': {
                    'group_id': '1072756612',
                    'task_type': 'weekly_report_alyx_illustration_analyzer',
                    'correlation': {'task_id': submitted[-1]['task_id']},
                },
            })
            meta = json.loads(weekly.metadata_path('2026-W20', '1072756612').read_text(encoding='utf-8'))
        finally:
            weekly.STATE_BASE = original_state
            weekly.get_qqmanager_group_memory_root = original_memory_root
            weekly._weekly_allowed_group_ids = original_allowed_groups
            weekly.configure_framework_bridge(original_bridge)
            weekly._render_weekly_dynamic_report = original_render

    assert [item['payload']['task_type'] for item in submitted] == [
        f'weekly_report_{section}_analyzer' for section in weekly.WEEKLY_ANALYZER_SECTION_ORDER
    ]
    assert {item['session_id'] for item in submitted} == {'business:weekly-report:1072756612:2026-W20'}
    assert all('persistent_session_key' not in item['payload'] for item in submitted)
    assert all('debug_backend' not in item['payload'] for item in submitted)
    assert outcome['status'] == 'ready_delivery'
    assert outcome['media'] == [status['final_image_path']]
    assert outcome['reply_text'].startswith('2026年20周军团周报放送中~')
    assert status['status'] == 'ready_delivery'
    assert finalized is True
    assert meta['finalized_at']
    assert meta['final_image_path'] == outcome['media'][0]


def test_weekly_plugin_consumes_final_air_delivery_receipt():
    original = weekly.mark_weekly_report_output_delivered
    observed = []
    try:
        weekly.mark_weekly_report_output_delivered = lambda event: observed.append(event) or True
        result = WeeklyLegionReportPlugin().on_event({
            'event_type': 'air.model_output_delivered.v1',
            'payload': {'task_type': 'weekly_report_alyx_illustration_analyzer'},
        })
    finally:
        weekly.mark_weekly_report_output_delivered = original

    assert observed
    assert result.type.value == 'HANDOFF'
    assert result.reason == 'weekly_report_delivery_finalized'

def test_weekly_analyzer_does_not_use_alyx_content_prefilter_helpers():
    source = Path(weekly.__file__).read_text(encoding='utf-8')

    assert '_weekly_high_energy_quote_candidates' not in source
    assert '_weekly_member_profile_context' not in source
    assert 'weekly_report_high_energy_quote_candidates' not in source
    assert 'weekly_report_member_profile_context' not in source
    assert 'group_memory_topic_request' not in source


def test_weekly_analyzer_submit_failure_is_persisted_without_worker_fallback():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_state = weekly.STATE_BASE
        original_bridge = weekly._FRAMEWORK_BRIDGE
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._write_generation_status('1072756612', '2026-W20', {
                'group_id': '1072756612', 'week_id': '2026-W20',
                'status': 'running', 'analyzer_run_id': 'run-1',
                'analyzer_fingerprint': 'fingerprint-1',
            })
            weekly.configure_framework_bridge(_framework_bridge(
                air_submitter=lambda *_args, **_kwargs: (_ for _ in ()).throw(ConnectionError('offline')),
            ))
            result = weekly._queue_weekly_analyzer_section(
                section='topics', week_id='2026-W20', group_id='1072756612',
                structured={}, memory_window={}, base_context='context', previous_sections={},
                fingerprint='fingerprint-1', run_id='run-1', collage_path_value='',
                requested_by='owner', trigger_reason='manual',
            )
            status = weekly._read_generation_status('1072756612', '2026-W20')
        finally:
            weekly.STATE_BASE = original_state
            weekly.configure_framework_bridge(original_bridge)

    assert result == {'status': 'submit_failed', 'error_type': 'ConnectionError'}
    assert status['status'] == 'failed'
    assert status['error_type'] == 'air_mcp_submit_failed'
    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert '_weekly_gateway_preflight' not in source
    assert '/session-outputs' not in source

def test_weekly_analyzer_rejects_wrong_section_reply_contract():
    parsed = {
        'section': 'topics',
        'topics': [{'title': '错栏话题', 'summary': '不应被高能发言接收'}],
        'confidence': 0.8,
    }
    results = {
        'high_energy_quotes': {
            'ok': False,
            'parsed': parsed,
            'contract_error': weekly._weekly_analyzer_section_contract_error('high_energy_quotes', parsed),
        },
    }

    assert results['high_energy_quotes']['contract_error'] == 'high_energy_quotes:wrong_section'
    assert weekly._weekly_required_analyzer_section_error(results, 'high_energy_quotes') == 'high_energy_quotes:wrong_section'


def test_weekly_required_section_failure_stops_chain_and_returns_air_failure_reply():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_state = weekly.STATE_BASE
        original_bridge = weekly._FRAMEWORK_BRIDGE
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.configure_framework_bridge(_framework_bridge(
                air_submitter=lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError('must not queue next section')),
            ))
            weekly._write_generation_status('1072756612', '2026-W20', {
                'group_id': '1072756612', 'week_id': '2026-W20', 'status': 'waiting_model',
                'analyzer_run_id': 'run-1', 'analyzer_fingerprint': 'fingerprint-1',
                'analyzer_pending_section': 'topics',
                'analyzer_pending_marker': 'run-1:topics:fingerprint-1',
                'analyzer_pending_task_id': 'task-1',
            })
            outcome = weekly.complete_weekly_analyzer_section({
                'operation': weekly.WEEKLY_ANALYZER_COMPLETION_OPERATION,
                'group_id': '1072756612', 'week_id': '2026-W20',
                'section': 'topics', 'fingerprint': 'fingerprint-1',
                'run_id': 'run-1', 'request_marker': 'run-1:topics:fingerprint-1',
                'task_id': 'task-1',
            }, 'NO_REPLY')
            status = weekly._read_generation_status('1072756612', '2026-W20')
        finally:
            weekly.STATE_BASE = original_state
            weekly.configure_framework_bridge(original_bridge)

    assert outcome['status'] == 'failed'
    assert '核心栏目没有通过验收' in outcome['reply_text']
    assert outcome['media'] == []
    assert status['status'] == 'failed'
    assert status['error_type'] == 'weekly_analyzer_contract_failed'


def test_weekly_empty_high_energy_quotes_fails_required_section():
    parsed = {'section': 'high_energy_quotes', 'high_energy_quotes': [], 'reason': 'empty'}
    result = {
        'high_energy_quotes': {
            'ok': True, 'parsed': parsed, 'contract_error': '',
        },
    }

    assert weekly._weekly_required_analyzer_section_error(
        result, 'high_energy_quotes',
    ) == 'high_energy_quotes:empty'

def test_weekly_generation_output_collection_excludes_stale_final_report_when_strict():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_state = weekly.STATE_BASE
        try:
            weekly.STATE_BASE = root / 'state'
            week_id = '2026-W20'
            group_id = '1072756612'
            wd = weekly.week_dir(week_id, group_id)
            wd.mkdir(parents=True, exist_ok=True)
            stale_final = wd / 'final_report.jpg'
            stale_final.write_bytes(b'stale final')
            collage = wd / 'weekly_report_collage.jpg'
            collage.write_bytes(b'current collage')
            weekly._write_generation_status(group_id, week_id, {
                'group_id': group_id,
                'week_id': week_id,
                'status': 'success',
                'output_files': [str(stale_final)],
            })

            strict = weekly._collect_weekly_output_images(
                group_id,
                week_id,
                {'collage_path': str(collage), 'dynamic_report_path': ''},
                include_existing=False,
            )
            strict_selected, _ = weekly._select_final_report_image(group_id, week_id, strict)
            permissive = weekly._collect_weekly_output_images(
                group_id,
                week_id,
                {'collage_path': str(collage), 'dynamic_report_path': ''},
                include_existing=True,
            )
        finally:
            weekly.STATE_BASE = original_state

        assert str(stale_final) not in strict
        assert strict == [str(collage)]
        assert strict_selected == ''
        assert str(stale_final) in permissive


def test_weekly_report_uses_current_week_uploads_and_previous_week_group_memory():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        current_now = datetime(2026, 7, 27, 9, 30, tzinfo=ZoneInfo('Europe/Berlin'))
        current_week = '2026-W31'
        previous_week_days = [f'2026-07-{day:02d}' for day in range(20, 27)]
        out_of_window_days = ['2026-07-13', '2026-07-19', '2026-07-27']
        memory_root = root / 'group_memory'
        memory_root.mkdir()
        for day in previous_week_days + out_of_window_days:
            (memory_root / f'group_memory_111840729_{day}.md').write_text(f'- memory {day}\n', encoding='utf-8')

        original_state = weekly.STATE_BASE
        original_now = weekly._berlin_now
        original_memory_root = weekly.get_qqmanager_group_memory_root
        original_allowed_groups = weekly._weekly_allowed_group_ids
        original_load_subgroups = weekly._load_subgroups
        original_allowed_subgroups = weekly._allowed_subgroup_names
        try:
            weekly.STATE_BASE = root / 'state'
            weekly._berlin_now = lambda: current_now
            weekly.get_qqmanager_group_memory_root = lambda: memory_root
            weekly._weekly_allowed_group_ids = lambda: {'111840729'}
            weekly._load_subgroups = lambda: [{'name': 'HHC-A'}]
            weekly._allowed_subgroup_names = lambda: ['HHC-A']
            upload_path = weekly.uploads_dir(weekly.current_week_id(), '111840729') / 'current-week-upload.jpg'
            upload_path.parent.mkdir(parents=True, exist_ok=True)
            upload_path.write_bytes(b'current week upload')
            metadata = {
                'week_id': current_week,
                'group_id': '111840729',
                'items': [{
                    'submission_id': 'current-week-submission',
                    'message_id': 'current-week-message',
                        'subgroup': 'HHC-A',
                        'image_path': str(upload_path),
                        'download_status': 'downloaded',
                        'received_at': current_now.isoformat(),
                        'uploaded_at': current_now.isoformat(),
                        'image_validation': {
                            'is_valid': True,
                            'image_validation_status': 'validated',
                            'screenshot_kind': 'weekly_task_progress',
                            'visible_evidence': ['军团任务', '奖励进度 7/10'],
                            'detected_progress': '7/10',
                            'completed_rewards': 7,
                        'total_rewards': 10,
                        'ranking_members': [{'rank': 1, 'name': 'Ace', 'score': 120}],
                    },
                }],
            }
            weekly.metadata_path(current_week, '111840729').parent.mkdir(parents=True, exist_ok=True)
            weekly._save_json(weekly.metadata_path(current_week, '111840729'), metadata)

            structured = weekly._structured_weekly_report_payload(current_week, '111840729')
        finally:
            weekly.STATE_BASE = original_state
            weekly._berlin_now = original_now
            weekly.get_qqmanager_group_memory_root = original_memory_root
            weekly._weekly_allowed_group_ids = original_allowed_groups
            weekly._load_subgroups = original_load_subgroups
            weekly._allowed_subgroup_names = original_allowed_subgroups

    assert structured['week_id'] == current_week
    assert structured['subgroups'][0]['name'] == 'HHC-A'
    assert structured['subgroups'][0]['progress'] == '7/10'
    memory_request = structured['group_memory_retrieval_request']
    assert memory_request['start_date'] == '2026-07-20'
    assert memory_request['end_date'] == '2026-07-26'
    assert memory_request['owner'] == 'qqma'
    assert memory_request['contract'] == 'qqma_memory_retrieval_then_section_json'
    assert {Path(path).name for path in memory_request['files']} == {
        f'group_memory_111840729_{day}.md' for day in previous_week_days
    }
    assert not any(day in json.dumps(memory_request, ensure_ascii=False) for day in out_of_window_days)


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

    left_tail_x, left_tail_y = left['tail_anchor']
    right_tail_x, right_tail_y = right['tail_anchor']
    left_avatar_center = (left['avatar_box'][0] + left['avatar_box'][2]) // 2
    right_avatar_center = (right['avatar_box'][0] + right['avatar_box'][2]) // 2

    assert abs(left_avatar_center - left_tail_x) <= 1
    assert abs(right_avatar_center - right_tail_x) <= 1
    assert left['avatar_box'][1] < left_tail_y < left['avatar_box'][3]
    assert right['avatar_box'][1] < right_tail_y < right['avatar_box'][3]
    assert left_tail_y == left['bubble_box'][3]
    assert right_tail_y == right['bubble_box'][3]
    assert left['avatar_box'][1] > left['text_box'][3]
    assert right['avatar_box'][1] > right['text_box'][3]
    assert left['text_box'][0] > left['bubble_box'][0]
    assert right['text_box'][2] < right['bubble_box'][2]


def test_weekly_quote_bubble_renderer_has_no_script_drawn_frame_fallback():
    source = inspect.getsource(weekly._draw_weekly_quote_bubble)

    assert '_paste_weekly_asset' in source
    assert 'rounded_rectangle' not in source
    assert 'polygon' not in source
    assert 'draw.line' not in source


def test_weekly_commentary_layout_uses_tight_independent_note_row():
    image = Image.new('RGBA', (1080, 600), (255, 255, 255, 0))
    draw = ImageDraw.Draw(image)
    metrics = weekly._weekly_commentary_layout_metrics(
        draw,
        width=1080,
        margin=54,
        categories=[
            {'title': '版本讨论', 'percentage': '60%', 'comment': '质量较高。'},
            {'title': '军团协调', 'percentage': '40%', 'comment': '节奏清楚。'},
        ],
        comment_text='本周总评短句。',
        h3_font=weekly._weekly_font(27, bold=True),
        small_font=weekly._weekly_font(21),
        body_font=weekly._weekly_font(23),
    )

    assert metrics['row_heights'] == [150]
    assert metrics['note_h'] < metrics['note_row_h']
    assert metrics['note_w'] < metrics['panel_w']
    assert metrics['block_h'] == 34 + metrics['category_h'] + 28 + metrics['note_row_h'] + 26



def test_chat_screenshot_with_progress_text_is_rejected_before_cache_write():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'chat.jpg'
        image.write_bytes(b'qq chat screenshot containing bot progress reply')
        result = weekly._validation_from_qqma_weekly_reply(json.dumps({
            '军团': '',
            '进度': '',
            '贡献排行': [],
        }, ensure_ascii=False), image_path=str(image))
        assert result['is_valid'] is False
        assert result['image_validation_status'] == 'invalid_image'
        assert result['reason'] == 'qqma_progress_missing'
        assert result['detected_progress'] == ''

def test_invalid_chat_screenshot_cache_is_terminal_not_rerun_pending():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'chat.jpg'
        image.write_bytes(b'qq chat screenshot')
        validation = weekly._empty_validation('not_weekly_task_screenshot:chat_screenshot', 'invalid_image')
        item = {
            'message_id': 'invalid-chat',
            'image_validation': validation,
            'image_validation_cache': {
                **weekly._image_stat_signature(str(image)),
                'validated_at': '2026-07-29T10:00:00+00:00',
                'validator_version': weekly.VALIDATOR_VERSION,
            },
        }

        cache_hit, reason = weekly._validation_cache_matches(item, str(image))

        assert cache_hit is True
        assert reason == 'cache_valid'
        assert 'invalid_image' not in weekly.QQMA_PARSE_PENDING_STATUSES

def test_weekly_upload_replies_when_qqma_parse_pending():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_bridge = weekly._FRAMEWORK_BRIDGE
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly.configure_framework_bridge(_framework_bridge(air_submitter=lambda _payload, _scene, _user_id, _group_id, _message_id, session_id: {'task_id': 'task-pending', 'session_id': session_id}))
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
            weekly.configure_framework_bridge(original_bridge)
            weekly.PROCESSED_MESSAGES_PATH = original_processed_path
        assert isinstance(result, str)
        assert '收到 HHC-B 本周汇报截图' in result
        assert '正在识别进度' in result
        assert '完成后会自动回送结果' in result
        meta = json.loads(meta_path.read_text(encoding='utf-8'))
        item = meta['items'][0]
        assert item['subgroup'] != 'unknown'
        assert item['image_validation']['image_validation_status'] == 'air_mcp_pending'
        assert item['image_validation']['air_task_status'] == 'queued'
        assert item['image_validation']['is_valid'] is False


def test_weekly_upload_rejected_after_report_finalized_without_cache_write():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        source = root / 'source.jpg'
        source.write_bytes(b'raw weekly screenshot')
        original_state = weekly.STATE_BASE
        original_is_report = weekly._is_report_group
        original_week = weekly.current_week_id
        original_bridge = weekly._FRAMEWORK_BRIDGE
        original_processed_path = weekly.PROCESSED_MESSAGES_PATH
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.PROCESSED_MESSAGES_PATH = weekly.STATE_BASE / 'processed_messages.json'
            weekly._is_report_group = lambda _group_id: True
            weekly.current_week_id = lambda: '2026-W20'
            weekly.configure_framework_bridge(_framework_bridge(air_submitter=lambda *_args: (_ for _ in ()).throw(AssertionError('finalized upload must not queue AIR task'))))
            weekly._save_json(weekly.metadata_path('2026-W20', '111840729'), {
                'week_id': '2026-W20',
                'group_id': '111840729',
                'items': [],
                'finalized_at': '2026-05-18T12:00:00+00:00',
                'finalized_by': '534612161',
            })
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
            weekly.configure_framework_bridge(original_bridge)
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


def test_weekly_runtime_has_no_direct_worker_or_session_polling_path():
    source = Path(weekly.__file__).read_text(encoding='utf-8')

    assert '_post_worker_json' not in source
    assert '_resolve_qqma_json_reply' not in source
    assert '/session-outputs' not in source
    assert 'generate_model_reply' not in source
    assert 'persistent_session_key' not in source

def test_weekly_air_completion_adopts_pending_submission_only():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        original_state = weekly.STATE_BASE
        original_bridge = weekly._FRAMEWORK_BRIDGE
        try:
            weekly.STATE_BASE = root / 'state'
            weekly.configure_framework_bridge(_framework_bridge())
            group_id = '111840729'
            week_id = '2026-W20'
            image_path = root / 'weekly.jpg'
            image_path.write_bytes(b'fake')
            weekly._save_json(weekly.metadata_path(week_id, group_id), {
                'week_id': week_id,
                'group_id': group_id,
                'items': [{
                    'submission_id': 'sub-1',
                    'message_id': 'msg-1',
                    'subgroup': 'HHC-L',
                    'download_status': 'downloaded',
                    'image_path': str(image_path),
                    'image_validation': {'image_validation_status': 'qqma_parse_failed', 'is_valid': False, 'air_task_status': 'queued', 'request_marker': 'marker-1'},
                }],
            })
            outcome = weekly.complete_weekly_image_parse({
                'operation': weekly.WEEKLY_IMAGE_COMPLETION_OPERATION,
                'group_id': group_id,
                'week_id': week_id,
                'submission_id': 'sub-1',
                'image_path': str(image_path),
                'request_marker': 'marker-1',
            }, json.dumps({'军团': 'L团', '进度': '10/10', '贡献排行': []}, ensure_ascii=False))
            meta = json.loads(weekly.metadata_path(week_id, group_id).read_text(encoding='utf-8'))
        finally:
            weekly.STATE_BASE = original_state
            weekly.configure_framework_bridge(original_bridge)

    assert outcome['status'] == 'validated'
    item = meta['items'][0]
    assert item['image_validation']['image_validation_status'] == 'validated'
    assert item['image_validation']['detected_progress'] == '10/10'
    assert item['image_validation_cache']['air_mcp_completed'] is True


if __name__ == '__main__':
    test_weekly_analyzer_uses_stable_air_business_session()
    test_x7_task_round_text_is_not_normalized_as_reward_progress()
    test_weekly_image_parse_queues_air_mcp_task_after_submission_is_persisted()
    test_weekly_image_parse_completion_adopts_same_submission_and_returns_notice()
    test_weekly_image_output_postprocessor_suppresses_raw_model_json()
    test_weekly_analyzer_output_postprocessor_returns_final_media_through_air()
    test_store_item_uses_qqma_subgroup_when_text_lacks_subgroup()
    test_store_item_upgrades_broad_hhc_to_specific_qqma_subgroup()
    test_direct_subgroup_missing_image_mentions_requested_subgroup()
    test_weekly_chat_about_weekly_session_does_not_trigger_upload_prompt()
    test_weekly_embedded_generate_command_does_not_trigger_upload_prompt()
    test_weekly_embedded_upload_command_does_not_trigger_upload_prompt()
    test_weekly_explicit_upload_still_prompts_for_missing_image()
    test_weekly_analyzer_has_no_backend_specific_model_pin()
    test_weekly_summary_chains_all_sections_through_one_air_session_and_finalizes_after_delivery()
    test_weekly_report_top_contributors_filters_reward_threshold()
    test_weekly_quote_bubble_layout_uses_image2_asset_tail_anchor()
    test_weekly_quote_alyx_emotion_assets_are_manifested_transparent_pngs()
    test_weekly_quote_bubble_reserves_space_for_alyx_emotion_sticker()
    test_weekly_renderer_pastes_alyx_emotion_sticker_in_quote_commentary()
    test_weekly_quote_text_box_fits_three_lines_inside_plugin_bubble_safe_area()
    test_weekly_large_card_candidates_exclude_small_note_and_legacy_panel_assets()
    test_weekly_frame_asset_uses_nine_slice_instead_of_whole_image_distortion()
    test_weekly_quote_bubble_adapts_to_short_and_long_text()
    test_weekly_quote_bubble_reserves_space_for_alyx_comment()
    test_weekly_hero_height_grows_for_long_mini_report_summary()
    test_weekly_quote_bubble_layout_anchors_avatar_to_asset_tail()
    test_weekly_commentary_layout_uses_tight_independent_note_row()
    test_chat_screenshot_with_progress_text_is_rejected_before_cache_write()
    test_weekly_upload_replies_when_qqma_parse_pending()
    test_weekly_runtime_has_no_direct_worker_or_session_polling_path()
    test_weekly_air_completion_adopts_pending_submission_only()
    test_weekly_upload_rejected_after_report_finalized_without_cache_write()
    test_weekly_manual_progress_correction_rejected_after_report_finalized()
    print('OK: weekly report raw-image QQMA workflow verified')
