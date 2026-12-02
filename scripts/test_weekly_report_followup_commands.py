#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from PIL import Image, ImageDraw

from alyx_interaction_runtime.app.snowluma_client import SnowlumaClientService
from plugins.non_at_business import runtime as non_at_group_commands
from plugins.weekly_legion_report import runtime as weekly
from plugins.weekly_legion_report import plugin as weekly_plugin_module
from plugins.weekly_legion_report.plugin import (
    WEEKLY_QQMA_TURN_POLICY_OPERATION,
    WeeklyLegionReportPlugin,
)
from alyx_plugin_sdk import FrameworkBridge, PluginContext, PluginServices


def _mentioned_ctx(group_id: str, user_id: str = '534612161') -> dict:
    return {
        'group_id': group_id,
        'user_id': user_id,
        'raw_text': '@Alyx',
        'has_bot_mention': True,
        'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
    }


def _patch(obj, name, value):
    old = getattr(obj, name)
    setattr(obj, name, value)
    return old


def test_followup_prompt_appended_once():
    text = weekly._with_weekly_followup_prompt('周报正文')
    assert '周报正文' in text
    assert '1. 转发到主群' in text
    assert '2. 结算本周功勋奖励' in text
    assert weekly._with_weekly_followup_prompt(text) == text


def test_qqma_turn_policy_is_owned_by_weekly_plugin() -> None:
    bridge = FrameworkBridge(
        feature_config=lambda _feature: {}, project_root=Path('.'), service_root=Path('.'),
        session_key=lambda value: value, audit_event=lambda _event, _payload: None,
        preview_text=lambda value, _limit: value, safe_group_id=lambda value: value,
        worker_post_json=lambda *_args: {}, send_group_text=lambda *_args, **_kwargs: {},
        mark_group_essence=lambda _message_id: {},
        feature_enabled_lookup=lambda group_id, feature: group_id == 'g1' and feature == 'weekly_report',
    )
    plugin = WeeklyLegionReportPlugin(services=PluginServices(framework=bridge))
    controlled = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': WEEKLY_QQMA_TURN_POLICY_OPERATION,
        '_alyx_internal_payload': {'group_id': 'g1', 'content': '普通文本', 'raw_text': '生成本周汇报'},
    })).to_legacy()
    disabled = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': WEEKLY_QQMA_TURN_POLICY_OPERATION,
        '_alyx_internal_payload': {'group_id': 'g2', 'content': '查看本周汇报状态', 'raw_text': ''},
    })).to_legacy()
    unrelated = plugin.on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': WEEKLY_QQMA_TURN_POLICY_OPERATION,
        '_alyx_internal_payload': {'group_id': 'g1', 'content': '周报进度如何', 'raw_text': ''},
    })).to_legacy()
    unavailable = WeeklyLegionReportPlugin().on_message(PluginContext(content='', extras={
        '_alyx_internal_operation': WEEKLY_QQMA_TURN_POLICY_OPERATION,
        '_alyx_internal_payload': {'group_id': 'g1', 'content': '生成本周汇报', 'raw_text': ''},
    })).to_legacy()
    assert controlled['decision'] == {'outcome': 'apply'}
    assert disabled['decision'] == {'outcome': 'pass'}
    assert unrelated['decision'] == {'outcome': 'pass'}
    assert unavailable['decision'] == {'outcome': 'failed', 'error': 'RuntimeError'}
    source = Path(weekly_plugin_module.__file__).read_text(encoding='utf-8')
    assert 'alyx_interaction_runtime.app.group_registry' not in source


def test_main_group_id_uses_single_weekly_report_config_owner():
    old_cfg = weekly._load_alyx_cfg
    old_allowed = weekly._weekly_allowed_group_ids
    try:
        weekly._weekly_allowed_group_ids = lambda: {'1072756612'}
        weekly._load_alyx_cfg = lambda: {'weekly_report': {
            'main_group_id': '111840729',
            'target_main_group_id': '469117293',
            'forward_main_group_id': '894271601',
        }}
        assert weekly._weekly_main_group_id() == '111840729'

        weekly._load_alyx_cfg = lambda: {'weekly_report': {
            'target_main_group_id': '469117293',
            'forward_main_group_id': '894271601',
        }}
        assert weekly._weekly_main_group_id() == '1072756612'
    finally:
        weekly._load_alyx_cfg = old_cfg
        weekly._weekly_allowed_group_ids = old_allowed


def test_snowluma_album_upload_transfers_original_local_bytes():
    with tempfile.TemporaryDirectory() as td:
        image = Path(td) / 'final_report.jpg'
        image.write_bytes(b'fake image bytes')
        captured = {}

        client = object.__new__(SnowlumaClientService)
        client.runtime = 'snowluma'
        client.call_api = lambda action, payload, timeout=12: captured.update({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

        result = client.upload_image_to_qun_album('111840729', 'album-123', '周报', str(image))

        assert result['ok'] is True
        assert captured['action'] == 'upload_image_to_qun_album'
        assert captured['payload']['group_id'] == 111840729
        assert captured['payload']['album_id'] == 'album-123'
        assert captured['payload']['album_name'] == '周报'
        assert captured['payload']['file'].startswith('base64://')
        assert base64.b64decode(captured['payload']['file'][9:]) == image.read_bytes()
        result = client.upload_image_to_qun_album('111840729', 'album-123', '周报', f'file://{image}')
        assert result['ok'] is True
        assert base64.b64decode(captured['payload']['file'][9:]) == image.read_bytes()
        assert captured['timeout'] == 120


def test_snowluma_album_upload_preserves_remote_sources_and_rejects_missing_local_file():
    with tempfile.TemporaryDirectory() as td:
        captured = {}

        client = object.__new__(SnowlumaClientService)
        client.runtime = 'snowluma'
        client.call_api = lambda action, payload, timeout=12: captured.update({'action': action, 'payload': payload, 'timeout': timeout}) or {'ok': True}

        for source in ('https://example.test/report.jpg', 'base64://aW1hZ2U='):
            result = client.upload_image_to_qun_album('111840729', 'album-123', '周报', source)
            assert result['ok'] is True
            assert captured['payload']['file'] == source
            assert captured['timeout'] == 120
        captured.clear()
        result = client.upload_image_to_qun_album('111840729', 'album-123', '周报', str(Path(td) / 'missing.jpg'))
        assert result == {'ok': False, 'error': 'album_image_read_failed: FileNotFoundError'}
        assert captured == {}


def test_forward_uploads_stored_long_image_to_main_group_album():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_main_group = weekly._weekly_main_group_id
        old_album = weekly._weekly_main_group_album
        old_client = weekly.get_snowluma_client
        old_mixed = weekly.send_group_mixed_text_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly._weekly_main_group_id = lambda: '469117293'
            weekly._weekly_main_group_album = lambda: ('album-123', '周报')
            uploads = []

            class FakeSnowluma:
                def upload_image_to_qun_album(self, group_id, album_id, album_name, file_path):
                    uploads.append((group_id, album_id, album_name, file_path))
                    return {'ok': True}

            weekly.get_snowluma_client = lambda: FakeSnowluma()
            weekly.send_group_mixed_text_image = lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError('must not send mixed group message'))
            gid = '1072756612'
            wd = weekly.week_dir('2026-W21', gid)
            wd.mkdir(parents=True)
            image = wd / 'final_report.jpg'
            image.write_bytes(b'fake image')
            weekly._save_json(weekly.metadata_path('2026-W21', gid), {
                'week_id': '2026-W21',
                'group_id': gid,
                'items': [],
                'finalized_at': '2026-05-18T00:00:00+00:00',
                'finalized_by': '534612161',
                'final_report_text': '周报正文',
                'final_image_path': str(image),
            })
            result = weekly.try_handle('转发到主群', _mentioned_ctx(gid))
            assert '已将本周汇报长图上传到主群 469117293 的周报相册' in result
            assert uploads == [('469117293', 'album-123', '周报', str(image))]
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly._weekly_main_group_id = old_main_group
            weekly._weekly_main_group_album = old_album
            weekly.get_snowluma_client = old_client
            weekly.send_group_mixed_text_image = old_mixed


def test_forward_uses_album_upload_without_text_or_image_send_fallbacks():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_main_group = weekly._weekly_main_group_id
        old_album = weekly._weekly_main_group_album
        old_client = weekly.get_snowluma_client
        old_mixed = weekly.send_group_mixed_text_image
        old_text = weekly.send_group_text
        old_image = weekly.send_group_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly._weekly_main_group_id = lambda: '469117293'
            weekly._weekly_main_group_album = lambda: ('album-123', '周报')
            calls = {'album': 0, 'mixed': 0, 'text': 0, 'image': 0}
            class FakeSnowluma:
                def upload_image_to_qun_album(self, *args, **kwargs):
                    calls['album'] += 1
                    return {'ok': False, 'error': 'snowluma_api_failed', 'body': {'wording': 'ENOENT: album image is missing'}}
            weekly.get_snowluma_client = lambda: FakeSnowluma()
            weekly.send_group_mixed_text_image = lambda *args, **kwargs: calls.__setitem__('mixed', calls['mixed'] + 1) or {'success': False, 'error': 'mixed unavailable'}
            weekly.send_group_text = lambda *args, **kwargs: calls.__setitem__('text', calls['text'] + 1) or {'success': True}
            weekly.send_group_image = lambda *args, **kwargs: calls.__setitem__('image', calls['image'] + 1) or {'success': True}
            gid = '1072756612'
            wd = weekly.week_dir('2026-W21', gid)
            wd.mkdir(parents=True)
            image = wd / 'final_report.jpg'
            image.write_bytes(b'fake image')
            weekly._save_json(weekly.metadata_path('2026-W21', gid), {
                'week_id': '2026-W21',
                'group_id': gid,
                'items': [],
                'finalized_at': '2026-05-18T00:00:00+00:00',
                'finalized_by': '534612161',
                'final_report_text': '周报正文',
                'final_image_path': str(image),
            })
            result = weekly.try_handle('转发到主群', _mentioned_ctx(gid))
            assert '上传到主群周报相册失败喵' in result
            assert 'ENOENT: album image is missing' in result
            assert 'snowluma_api_failed' not in result
            assert calls == {'album': 1, 'mixed': 0, 'text': 0, 'image': 0}
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly._weekly_main_group_id = old_main_group
            weekly._weekly_main_group_album = old_album
            weekly.get_snowluma_client = old_client
            weekly.send_group_mixed_text_image = old_mixed
            weekly.send_group_text = old_text
            weekly.send_group_image = old_image


def test_forward_accepts_materialized_final_report_after_reopen():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_main_group = weekly._weekly_main_group_id
        old_album = weekly._weekly_main_group_album
        old_client = weekly.get_snowluma_client
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W31'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly._weekly_main_group_id = lambda: '111840729'
            weekly._weekly_main_group_album = lambda: ('album-456', '周报')
            uploads = []

            class FakeSnowluma:
                def upload_image_to_qun_album(self, group_id, album_id, album_name, file_path):
                    uploads.append((group_id, album_id, album_name, file_path))
                    return {'ok': True}

            weekly.get_snowluma_client = lambda: FakeSnowluma()
            gid = '469117293'
            wd = weekly.week_dir('2026-W31', gid)
            wd.mkdir(parents=True)
            image = wd / 'final_report.jpg'
            image.write_bytes(b'fake image')
            weekly._save_json(weekly.metadata_path('2026-W31', gid), {
                'week_id': '2026-W31',
                'group_id': gid,
                'items': [],
                'finalized_at': '',
                'finalized_by': '',
                'final_report_text': '周报正文',
                'final_image_path': str(image),
                'reopened_at': '2026-07-28T10:58:58+00:00',
            })

            result = weekly.try_handle('转发到主群', _mentioned_ctx(gid))

            assert '已将本周汇报长图上传到主群 111840729 的周报相册' in result
            assert uploads == [('111840729', 'album-456', '周报', str(image))]
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly._weekly_main_group_id = old_main_group
            weekly._weekly_main_group_album = old_album
            weekly.get_snowluma_client = old_client


def test_weekly_image_send_unknown_delivery_is_not_success():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_mixed = weekly.send_group_mixed_text_image
        old_text = weekly.send_group_text
        old_image = weekly.send_group_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W31'
            gid = '1072756612'
            wd = weekly.week_dir('2026-W31', gid)
            wd.mkdir(parents=True)
            image = wd / 'final_report.jpg'
            Image.new('RGB', (32, 32), 'white').save(image)
            calls = {'mixed': 0, 'text': 0, 'image': 0}
            weekly.send_group_mixed_text_image = lambda *args, **kwargs: calls.__setitem__('mixed', calls['mixed'] + 1) or {
                'success': True,
                'delivery_status': 'unknown',
                'delivery_status_unknown': True,
                'message': 'Timeout: NTEvent serviceAndMethod:NodeIKernelMsgService/sendMsg',
            }
            weekly.send_group_text = lambda *args, **kwargs: calls.__setitem__('text', calls['text'] + 1) or {'success': True}
            weekly.send_group_image = lambda *args, **kwargs: calls.__setitem__('image', calls['image'] + 1) or {'success': True}

            ok, err = weekly._send_weekly_images(gid, '2026-W31', '534612161', [str(image)], summary_text='周报正文')

            assert ok is False
            assert err == 'delivery_unknown'
            assert calls == {'mixed': 1, 'text': 0, 'image': 0}
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.send_group_mixed_text_image = old_mixed
            weekly.send_group_text = old_text
            weekly.send_group_image = old_image


def test_non_at_resend_weekly_report_long_image_reaches_weekly_plugin():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_image = weekly.send_group_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W35'
            weekly.is_feature_enabled = lambda group_id, feature: group_id == '469117293' and feature == 'weekly_report'
            weekly.is_leader_or_above = lambda user_id: user_id == '534612161'
            sent = []
            weekly.send_group_image = lambda group_id, image_url, **kwargs: sent.append((group_id, image_url, kwargs)) or {'success': True}

            gid = '469117293'
            wd = weekly.week_dir('2026-W35', gid)
            wd.mkdir(parents=True)
            image = wd / 'final_report.jpg'
            image.write_bytes(b'fake image')

            result = non_at_group_commands.route('重发本周汇报长图', {
                'scene': 'group',
                'group_id': gid,
                'user_id': '534612161',
                'raw_text': '重发本周汇报长图',
                'content': '重发本周汇报长图',
                'message_segments': [],
            })

            assert isinstance(result, dict)
            assert result.get('handled') is True
            assert result.get('reply') == '本周汇报长图已重新发送喵。'
            assert len(sent) == 1
            assert sent[0][0] == gid
            assert str(sent[0][1]).endswith('final_report.jpg')
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly.send_group_image = old_image


def test_commentary_categories_do_not_fallback_to_topics():
    topics = [
        {'title': '每周任务截图集中上传', 'summary': '各分团集中上传本周任务截图。', 'heat': 0.8},
        {'title': '足球活动奖励结算热潮', 'summary': '群友反复计算活动兑换收益。', 'heat': 0.6},
    ]

    categories = weekly._weekly_normalize_chat_quality_dimensions({'summary': '这周整体很热闹。'})

    assert categories == []
    assert all(item['name'] not in {topic['title'] for topic in topics} for item in categories)


def test_high_energy_quotes_use_dedicated_panel_without_synthetic_blank_rows():
    canvas = Image.new('RGBA', (1080, 1200), 'white')
    draw = ImageDraw.Draw(canvas)
    quote_margin = 44 + weekly._weekly_section_panel_padding()
    body_font = weekly._weekly_font(23)
    small_font = weekly._weekly_font(19)
    quotes = [
        {
            'speaker': f'群友{i}',
            'date': '2026-07-28',
            'text': '这是一条用于验证高能发言区高度预算的短摘。',
            'comment': 'Alyx点评不应该撑破底板。',
        }
        for i in range(6)
    ]

    measured = weekly._weekly_quotes_body_height(
        draw,
        width=1080,
        margin=quote_margin,
        quotes=quotes,
        body_font=body_font,
        small_font=small_font,
    )
    single_layout = weekly._weekly_quote_bubble_layout(
        'left',
        0,
        1080,
        quote_margin,
        draw=draw,
        speaker='群友',
        date='2026-07-28',
        text=quotes[0]['text'],
        comment=quotes[0]['comment'],
        header_font=small_font,
        body_font=body_font,
        comment_font=small_font,
    )
    one_quote_measured = weekly._weekly_quotes_body_height(
        draw,
        width=1080,
        margin=quote_margin,
        quotes=quotes[:1],
        body_font=body_font,
        small_font=small_font,
    )

    assert weekly.WEEKLY_SECTION_PANEL_ASSETS['quotes'] == 'section_panel_quotes.png'
    assert weekly.WEEKLY_SECTION_PANEL_ASSETS['quotes'] != 'alyx_note_bubble.png'
    assert measured >= weekly._weekly_quote_row_height(single_layout) * 6 - weekly.WEEKLY_QUOTE_ROW_GAP
    assert one_quote_measured < measured / 2


def test_high_energy_quote_bubble_tail_targets_avatar_center():
    canvas = Image.new('RGBA', (1080, 800), 'white')
    draw = ImageDraw.Draw(canvas)
    margin = 44 + weekly._weekly_section_panel_padding()
    body_font = weekly._weekly_font(23)
    small_font = weekly._weekly_font(19)

    for side in ('left', 'right'):
        layout = weekly._weekly_quote_bubble_layout(
            side,
            120,
            1080,
            margin,
            draw=draw,
            speaker='群友',
            date='2026-07-28',
            text='气泡尖要正好对准头像。',
            comment='Alyx点评也一起居中排。',
            header_font=small_font,
            body_font=body_font,
            comment_font=small_font,
        )
        tail_x, tail_y = layout['tail_anchor']
        center_x, center_y = layout['avatar_center']
        avatar_x0, _, avatar_x1, _ = layout['avatar_box']
        bubble_x0, _, bubble_x1, _ = layout['bubble_box']

        assert (tail_x, tail_y) == (center_x, center_y)
        assert bubble_x1 - bubble_x0 >= 740
        if side == 'left':
            assert center_x - margin <= weekly.WEEKLY_QUOTE_AVATAR_CENTER_INSET + 2
            assert avatar_x0 > margin
        else:
            assert 1080 - margin - center_x <= weekly.WEEKLY_QUOTE_AVATAR_CENTER_INSET + 2
            assert avatar_x1 < 1080 - margin


def test_final_report_selection_rejects_cross_group_and_regenerated_artifacts():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        try:
            weekly.STATE_BASE = Path(td)
            gid = '1072756612'
            other_gid = '469117293'
            current_dir = weekly.week_dir('2026-W31', gid)
            other_dir = weekly.week_dir('2026-W31', other_gid)
            current_dir.mkdir(parents=True)
            other_dir.mkdir(parents=True)
            stale = current_dir / 'final_report.regenerated_300s_20260727T112344Z.jpg'
            cross_group = other_dir / 'final_report.jpg'
            stale.write_bytes(b'stale')
            cross_group.write_bytes(b'other')

            selected, filtered = weekly._select_final_report_image(gid, '2026-W31', [str(stale), str(cross_group)])

            assert selected == ''
            assert filtered == []

            canonical = current_dir / 'final_report.jpg'
            canonical.write_bytes(b'current')
            selected, _ = weekly._select_final_report_image(gid, '2026-W31', [str(stale), str(cross_group), str(canonical)])

            assert selected == str(canonical)
        finally:
            weekly.STATE_BASE = old_state


def test_status_command_uses_local_summary_without_sync_revalidation():
    old_current_week = weekly.current_week_id
    old_is_feature = weekly.is_feature_enabled
    old_role = weekly.is_deputy_or_above
    old_resolve = weekly._resolve_pending_images
    old_status = weekly._status_text
    try:
        weekly.current_week_id = lambda now=None: '2026-W30'
        weekly.is_feature_enabled = lambda group_id, feature: True
        weekly.is_deputy_or_above = lambda user_id: True
        calls = {}

        def fake_resolve(week_id, group_id, force_revalidate=False):
            raise AssertionError('status command must not synchronously revalidate pending images')

        def fake_status(week_id=None, group_id=None, resolved_items=None, pending_download_count=None):
            calls['status'] = (week_id, group_id, resolved_items, pending_download_count)
            return 'local weekly status'

        weekly._resolve_pending_images = fake_resolve
        weekly._status_text = fake_status

        result = weekly.try_handle('查看本周汇报状态', _mentioned_ctx('469117293'))

        assert result == 'local weekly status'
        assert calls['status'] == ('2026-W30', '469117293', None, None)
    finally:
        weekly.current_week_id = old_current_week
        weekly.is_feature_enabled = old_is_feature
        weekly.is_deputy_or_above = old_role
        weekly._resolve_pending_images = old_resolve
        weekly._status_text = old_status


def test_status_text_separates_pending_parse_from_invalid_images():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_subgroups = weekly._load_subgroups
        old_allowed = weekly._allowed_subgroup_names
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W30'
            weekly._load_subgroups = lambda: [{'name': 'HHC-B'}]
            weekly._allowed_subgroup_names = lambda: ['HHC-B']
            weekly._save_json(weekly.metadata_path('2026-W30', '469117293'), {
                'week_id': '2026-W30',
                'group_id': '469117293',
                'items': [{
                    'subgroup': 'HHC-B',
                    'download_status': 'downloaded',
                    'image_validation': {
                        'is_valid': False,
                        'image_validation_status': 'qqma_parse_failed',
                    },
                }],
            })

            result = weekly._status_text('2026-W30', '469117293')

            assert '无效截图：0 张' in result
            assert '待复验：1 张' in result
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly._load_subgroups = old_subgroups
            weekly._allowed_subgroup_names = old_allowed


def test_async_generation_running_status_uses_parseable_stale_lock():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_gen_status = weekly.GEN_STATUS_PATH
        old_current_week = weekly.current_week_id
        old_material = weekly._has_weekly_generation_material
        old_run_job = weekly.run_weekly_report_job
        old_collect = weekly._collect_weekly_output_images
        old_send_images = weekly._send_weekly_images
        old_send_text = weekly.send_group_text
        old_thread = weekly.threading.Thread
        try:
            weekly.STATE_BASE = Path(td)
            weekly.GEN_STATUS_PATH = Path(td) / '_generation_status'
            weekly.current_week_id = lambda now=None: '2026-W31'
            weekly._has_weekly_generation_material = lambda group_id, week_id: (True, {'usable_count': 1})
            weekly.run_weekly_report_job = lambda **kwargs: {
                'collage_generated': True,
                'collage_input_count': 1,
                'pending_download_count': 0,
                'rejected_invalid_image_count': 0,
                'qqma_summary_text': '周报正文',
            }
            weekly._collect_weekly_output_images = lambda group_id, week_id, result=None: [str(Path(td) / 'final_report.jpg')]
            weekly._send_weekly_images = lambda *args, **kwargs: (True, '')
            weekly.send_group_text = lambda *args, **kwargs: {'success': True}
            class DormantThread:
                def __init__(self, *args, **kwargs):
                    self.args = args
                    self.kwargs = kwargs
                def start(self):
                    return None
                def is_alive(self):
                    return False
            weekly.threading.Thread = DormantThread

            now = datetime.now(timezone.utc)
            weekly._write_generation_status('469117293', '2026-W31', {
                'group_id': '469117293',
                'week_id': '2026-W31',
                'status': 'running',
                'started_at': now.isoformat(),
                'analyzer_fingerprint': 'same-input',
                'analyzer_sections': {'topics': {'ok': True, 'parsed': {'topics': []}}},
            })
            started, reason = weekly._start_async_generation('469117293', '534612161', 'manual')
            assert (started, reason) == (True, 'started')
            restarted = weekly._read_generation_status('469117293', '2026-W31')
            assert restarted['analyzer_fingerprint'] == 'same-input'
            assert restarted['analyzer_sections']['topics']['ok'] is True

            weekly._write_generation_status('469117293', '2026-W31', {
                'group_id': '469117293',
                'week_id': '2026-W31',
                'status': 'running',
                'started_at': now.isoformat(),
            })
            class LiveThread:
                def is_alive(self):
                    return True

            weekly.ASYNC_GEN_THREADS['469117293:2026-W31'] = LiveThread()
            started, reason = weekly._start_async_generation('469117293', '534612161', 'manual')
            assert (started, reason) == (False, 'already_running')
            weekly.ASYNC_GEN_THREADS.pop('469117293:2026-W31', None)

            weekly._write_generation_status('469117293', '2026-W31', {
                'group_id': '469117293',
                'week_id': '2026-W31',
                'status': 'running',
                'started_at': (now - timedelta(minutes=21)).isoformat(),
            })
            started, reason = weekly._start_async_generation('469117293', '534612161', 'manual')
            assert (started, reason) == (True, 'started')
        finally:
            weekly.STATE_BASE = old_state
            weekly.GEN_STATUS_PATH = old_gen_status
            weekly.current_week_id = old_current_week
            weekly._has_weekly_generation_material = old_material
            weekly.run_weekly_report_job = old_run_job
            weekly._collect_weekly_output_images = old_collect
            weekly._send_weekly_images = old_send_images
            weekly.send_group_text = old_send_text
            weekly.threading.Thread = old_thread


def test_summary_failure_never_sends_collage_or_previous_long_image():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_gen_status = weekly.GEN_STATUS_PATH
        old_current_week = weekly.current_week_id
        old_material = weekly._has_weekly_generation_material
        old_run_job = weekly.run_weekly_report_job
        old_collect = weekly._collect_weekly_output_images
        old_send_images = weekly._send_weekly_images
        old_send_text = weekly.send_group_text
        try:
            root = Path(td)
            weekly.STATE_BASE = root / 'state'
            weekly.GEN_STATUS_PATH = root / 'generation_status'
            weekly.current_week_id = lambda now=None: '2026-W39'
            stale = weekly.week_dir('2026-W39', '469117293') / 'final_report.jpg'
            collage = weekly.week_dir('2026-W39', '469117293') / 'weekly_report_collage.jpg'
            stale.parent.mkdir(parents=True, exist_ok=True)
            stale.write_bytes(b'old final report')
            collage.write_bytes(b'current collage')
            weekly._has_weekly_generation_material = lambda group_id, week_id: (True, {'usable_count': 1})
            weekly.run_weekly_report_job = lambda **kwargs: {
                'collage_generated': True,
                'collage_input_count': 1,
                'pending_download_count': 0,
                'rejected_invalid_image_count': 0,
                'qqma_summary_ok': False,
                'qqma_summary_error_type': 'upstream_unavailable',
                'qqma_summary_error_message': 'gateway health check failed',
                'qqma_summary_text': '',
            }
            weekly._collect_weekly_output_images = lambda group_id, week_id, result=None, **kwargs: [str(collage), str(stale)]
            image_calls = []
            weekly._send_weekly_images = lambda *args, **kwargs: image_calls.append((args, kwargs)) or (True, '')
            weekly.send_group_text = lambda *args, **kwargs: {'success': True}

            started, reason = weekly._start_async_generation('469117293', '534612161', 'manual')
            assert (started, reason) == (True, 'started')
            deadline = time.time() + 5
            status = weekly._read_generation_status('469117293', '2026-W39')
            while status.get('status') == 'running' and time.time() < deadline:
                time.sleep(0.01)
                status = weekly._read_generation_status('469117293', '2026-W39')
            assert image_calls == []
            assert status['status'] == 'failed'
            assert status['error_type'] == 'upstream_unavailable'
            assert status['image_send_status'] == 'skipped_summary_failed'
            resend_ok, resend_error = weekly._resend_weekly_report_long_image('469117293', '534612161')
            assert (resend_ok, resend_error) == (False, 'summary_failed')
            assert weekly._latest_weekly_report_payload('469117293', '2026-W39') == ('', '', '')
        finally:
            weekly.STATE_BASE = old_state
            weekly.GEN_STATUS_PATH = old_gen_status
            weekly.current_week_id = old_current_week
            weekly._has_weekly_generation_material = old_material
            weekly.run_weekly_report_job = old_run_job
            weekly._collect_weekly_output_images = old_collect
            weekly._send_weekly_images = old_send_images
            weekly.send_group_text = old_send_text


def test_final_generation_status_preserves_analyzer_cache():
    with tempfile.TemporaryDirectory() as td:
        old_gen_status = weekly.GEN_STATUS_PATH
        try:
            weekly.GEN_STATUS_PATH = Path(td) / '_generation_status'
            weekly._write_generation_status('469117293', '2026-W31', {
                'group_id': '469117293',
                'week_id': '2026-W31',
                'status': 'running',
                'analyzer_fingerprint': 'same-input',
                'analyzer_last_section': 'chat_quality_review',
                'analyzer_sections': {
                    'high_energy_quotes': {
                        'ok': True,
                        'parsed': {'high_energy_quotes': [{'quote': '继续冲'}]},
                    },
                },
            })

            final_status = weekly._preserve_weekly_analyzer_status_fields('469117293', '2026-W31', {
                'group_id': '469117293',
                'week_id': '2026-W31',
                'status': 'failed',
                'error_type': 'qqma_summary_failed',
            })

            assert final_status['analyzer_fingerprint'] == 'same-input'
            assert final_status['analyzer_last_section'] == 'chat_quality_review'
            assert final_status['analyzer_sections']['high_energy_quotes']['ok'] is True
        finally:
            weekly.GEN_STATUS_PATH = old_gen_status


def test_startup_repair_marks_interrupted_running_generation_failed():
    with tempfile.TemporaryDirectory() as td:
        old_gen_status = weekly.GEN_STATUS_PATH
        try:
            weekly.GEN_STATUS_PATH = Path(td) / '_generation_status'
            weekly._write_generation_status('469117293', '2026-W33', {
                'group_id': '469117293',
                'week_id': '2026-W33',
                'status': 'running',
                'requested_by': '534612161',
                'started_at': '2026-08-11T09:00:36+00:00',
                'finished_at': '',
                'output_files': [],
                'error': '',
            })
            weekly._write_generation_status('1072756612', '2026-W33', {
                'group_id': '1072756612',
                'week_id': '2026-W33',
                'status': 'success',
                'requested_by': '534612161',
                'started_at': '2026-08-11T08:00:36+00:00',
                'finished_at': '2026-08-11T08:05:36+00:00',
                'output_files': ['final_report.jpg'],
                'error': '',
            })

            result = weekly.repair_interrupted_generation_statuses_on_startup()

            assert result['repaired_count'] == 1
            repaired = weekly._read_generation_status('469117293', '2026-W33')
            assert repaired['status'] == 'failed'
            assert repaired['error_type'] == 'service_restarted_during_generation'
            assert repaired['image_send_status'] == 'interrupted_before_send'
            assert repaired['finished_at']

            unchanged = weekly._read_generation_status('1072756612', '2026-W33')
            assert unchanged['status'] == 'success'
            assert unchanged['error'] == ''
        finally:
            weekly.GEN_STATUS_PATH = old_gen_status


def test_weekly_summary_reuses_cached_analyzer_sections_after_restart():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_gen_status = weekly.GEN_STATUS_PATH
        old_order = weekly.WEEKLY_ANALYZER_SECTION_ORDER
        old_required = weekly.WEEKLY_REQUIRED_ANALYZER_SECTIONS
        old_structured = weekly._structured_weekly_report_payload
        old_section_request = weekly._request_qqma_weekly_analyzer_section
        try:
            weekly.STATE_BASE = Path(td)
            weekly.GEN_STATUS_PATH = Path(td) / '_generation_status'
            weekly.WEEKLY_ANALYZER_SECTION_ORDER = ('topics',)
            weekly.WEEKLY_REQUIRED_ANALYZER_SECTIONS = ('topics',)
            structured = {
                'week_id': '2026-W33',
                'subgroups': [{'name': 'HHC', 'progress': '10/10'}],
                'group_memory_retrieval_request': {},
            }
            fingerprint = weekly._weekly_analyzer_fingerprint(structured)
            cached_reply = json.dumps({
                'section': 'topics',
                'topics': [{'title': '已缓存主题', 'summary': '服务重启前完成的分段'}],
                'summary': '缓存命中',
                'confidence': 0.9,
            }, ensure_ascii=False)
            weekly._write_generation_status('469117293', '2026-W33', {
                'group_id': '469117293',
                'week_id': '2026-W33',
                'status': 'running',
                'analyzer_fingerprint': fingerprint,
                'analyzer_sections': {
                    'topics': {
                        'ok': True,
                        'reply': cached_reply,
                        'parsed': json.loads(cached_reply),
                        'contract_error': '',
                    },
                },
            })
            weekly._structured_weekly_report_payload = lambda week_id, group_id: structured

            def fail_if_called(**kwargs):
                raise AssertionError('cached section should not be requested again')

            weekly._request_qqma_weekly_analyzer_section = fail_if_called

            result = weekly._request_qqma_weekly_summary('2026-W33', '469117293', str(Path(td) / 'weekly_report_collage.jpg'))

            assert result['ok'] is True
            assert result['raw']['section_results']['topics']['raw'] == {'cached': True}
        finally:
            weekly.STATE_BASE = old_state
            weekly.GEN_STATUS_PATH = old_gen_status
            weekly.WEEKLY_ANALYZER_SECTION_ORDER = old_order
            weekly.WEEKLY_REQUIRED_ANALYZER_SECTIONS = old_required
            weekly._structured_weekly_report_payload = old_structured
            weekly._request_qqma_weekly_analyzer_section = old_section_request


def test_weekly_analyzer_fingerprint_includes_prompt_contract_version():
    old_version = weekly.WEEKLY_ANALYZER_PROMPT_CONTRACT_VERSION
    structured = {
        'week_id': '2026-W33',
        'subgroups': [{'name': 'HHC', 'progress': '10/10'}],
        'group_memory_retrieval_request': {},
    }
    try:
        first = weekly._weekly_analyzer_fingerprint(structured)
        weekly.WEEKLY_ANALYZER_PROMPT_CONTRACT_VERSION = old_version + '-next'
        assert weekly._weekly_analyzer_fingerprint(structured) != first
    finally:
        weekly.WEEKLY_ANALYZER_PROMPT_CONTRACT_VERSION = old_version


def test_weekly_subgroup_chart_label_uses_readable_short_names():
    assert weekly._weekly_subgroup_chart_label('HHC-A') == 'A团'
    assert weekly._weekly_subgroup_chart_label('HHC-V') == 'V团'
    assert weekly._weekly_subgroup_chart_label('HHC') == 'HHC'
    assert weekly._weekly_subgroup_chart_label('HHC-V') != 'C-V'


def test_settlement_command_requires_finalized_report_and_passes_effective_validation():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_members = weekly.role_members
        old_settle = weekly.settle_weekly_economy
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly.role_members = lambda role: ['leader1'] if role == 'leader' else ['deputy1']
            captured = {}
            def fake_settle(week_id, submissions, leaders, deputies):
                captured['week_id'] = week_id
                captured['submissions'] = submissions
                captured['leaders'] = leaders
                captured['deputies'] = deputies
                return {'settled': True, 'production_rows': [{'production': 14, 'tax': 2}], 'salary_rows': [{'amount': 5}, {'amount': 3}]}
            weekly.settle_weekly_economy = fake_settle
            gid = '1072756612'
            weekly._save_json(weekly.metadata_path('2026-W21', gid), {
                'week_id': '2026-W21',
                'group_id': gid,
                'finalized_at': '2026-05-18T00:00:00+00:00',
                'finalized_by': '534612161',
                'items': [{
                    'subgroup': 'HHC-A',
                    'download_status': 'downloaded',
                    'received_at': '2026-05-18T00:00:00+00:00',
                    'image_validation': {'is_valid': True, 'completed_rewards': 1, 'total_rewards': 10},
                    'manual_corrections': {'progress': {'detected_progress': '7/10', 'completed_rewards': 7, 'total_rewards': 10}},
                }],
            })
            result = weekly.try_handle('结算功勋奖励', _mentioned_ctx(gid))
            assert '本周功勋奖励已结算发放' in result
            assert captured['week_id'] == '2026-W21'
            assert captured['leaders'] == ['leader1']
            assert captured['deputies'] == ['deputy1']
            assert captured['submissions'][0]['image_validation']['completed_rewards'] == 7
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly.role_members = old_members
            weekly.settle_weekly_economy = old_settle


def test_settlement_accepts_materialized_final_report_after_reopen():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_members = weekly.role_members
        old_settle = weekly.settle_weekly_economy
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W31'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly.role_members = lambda role: []
            captured = {}

            def fake_settle(week_id, submissions, leaders, deputies):
                captured['week_id'] = week_id
                captured['submissions'] = submissions
                return {'settled': True, 'production_rows': [{'production': 20, 'tax': 4}], 'contribution_reward_rows': [{'amount': 3}], 'salary_rows': []}

            weekly.settle_weekly_economy = fake_settle
            gid = '469117293'
            wd = weekly.week_dir('2026-W31', gid)
            wd.mkdir(parents=True)
            image = wd / 'final_report.jpg'
            image.write_bytes(b'fake image')
            weekly._save_json(weekly.metadata_path('2026-W31', gid), {
                'week_id': '2026-W31',
                'group_id': gid,
                'finalized_at': '',
                'final_report_text': '周报正文',
                'final_image_path': str(image),
                'reopened_at': '2026-07-28T10:58:58+00:00',
                'items': [{
                    'subgroup': 'HHC-A',
                    'download_status': 'downloaded',
                    'received_at': '2026-07-28T10:00:00+00:00',
                    'image_validation': {'is_valid': True, 'completed_rewards': 10, 'total_rewards': 10},
                }],
            })

            result = weekly.try_handle('结算功勋奖励', _mentioned_ctx(gid))

            assert '本周功勋奖励已结算发放' in result
            assert captured['week_id'] == '2026-W31'
            assert captured['submissions'][0]['subgroup'] == 'HHC-A'
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly.role_members = old_members
            weekly.settle_weekly_economy = old_settle


def test_latest_subgroup_submission_owns_structured_payload_collage_and_settlement():
    from PIL import Image

    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_memory_window = weekly._weekly_group_memory_window
        old_subgroups = weekly._load_subgroups
        old_allowed = weekly._allowed_subgroup_names
        try:
            weekly.STATE_BASE = Path(td)
            weekly._weekly_group_memory_window = lambda week_id, days=7: {
                'group_ids': [gid],
                'root': td,
                'start_date': '2026-07-13',
                'end_date': '2026-07-19',
                'groups': [{'group_id': gid, 'files': []}],
                'files': [],
            }
            weekly._load_subgroups = lambda: [{'name': 'HHC'}, {'name': 'HHC-A'}]
            weekly._allowed_subgroup_names = lambda: ['HHC', 'HHC-A']
            gid = '469117293'
            wd = weekly.week_dir('2026-W30', gid)
            wd.mkdir(parents=True)
            old_img = wd / 'old.jpg'
            new_img = wd / 'new.jpg'
            Image.new('RGB', (100, 60), color=(255, 0, 0)).save(old_img)
            Image.new('RGB', (100, 60), color=(0, 255, 0)).save(new_img)
            weekly._save_json(weekly.metadata_path('2026-W30', gid), {
                'week_id': '2026-W30',
                'group_id': gid,
                'finalized_at': '2026-07-24T00:00:00+00:00',
                'items': [
                    {
                        'subgroup': 'HHC',
                        'download_status': 'downloaded',
                        'image_path': str(old_img),
                        'received_at': '2026-07-20T14:30:00+00:00',
                        'image_validation': {'is_valid': True, 'detected_progress': '4/10', 'completed_rewards': 4, 'total_rewards': 10},
                    },
                    {
                        'subgroup': 'HHC',
                        'download_status': 'downloaded',
                        'image_path': str(new_img),
                        'received_at': '2026-07-20T14:33:00+00:00',
                        'image_validation': {'is_valid': True, 'detected_progress': '10/10', 'completed_rewards': 10, 'total_rewards': 10},
                    },
                ],
            })

            structured = weekly._structured_weekly_report_payload('2026-W30', gid)
            hhc = [row for row in structured['subgroups'] if row['name'] == 'HHC']
            assert len(hhc) == 1
            assert hhc[0]['progress'] == '10/10'

            submissions = weekly._weekly_valid_settlement_submissions('2026-W30', gid)
            assert len(submissions) == 1
            assert submissions[0]['image_validation']['completed_rewards'] == 10

            metadata = weekly._load_json(weekly.metadata_path('2026-W30', gid), {})
            ok, collage = weekly._make_collage('2026-W30', gid, resolved_items=list(metadata.get('items') or []))
            assert ok is True
            assert Path(collage).exists()
            assert Path(str(submissions[0]['image_path'])).name == 'new.jpg'
        finally:
            weekly.STATE_BASE = old_state
            weekly._weekly_group_memory_window = old_memory_window
            weekly._load_subgroups = old_subgroups
            weekly._allowed_subgroup_names = old_allowed


def test_weekly_memory_window_uses_weekly_report_enabled_groups_for_member_portraits():
    with tempfile.TemporaryDirectory() as td:
        old_root = weekly.get_qqmanager_group_memory_root
        old_allowed = weekly._weekly_allowed_group_ids
        try:
            root = Path(td)
            (root / 'group_memory_1072756612_2026-07-20.md').write_text('[user_id: 534612161]\n本群消息\n', encoding='utf-8')
            (root / 'group_memory_469117293_2026-07-20.md').write_text('[user_id: 123]\n外群消息\n', encoding='utf-8')
            weekly.get_qqmanager_group_memory_root = lambda: root
            weekly._weekly_allowed_group_ids = lambda: {'469117293'}

            window = weekly._weekly_group_memory_window('2026-W31', '1072756612')

            assert window['group_ids'] == ['469117293']
            assert window['groups'] == [{
                'group_id': '469117293',
                'files': [str(root / 'group_memory_469117293_2026-07-20.md')],
            }]
            assert str(root / 'group_memory_1072756612_2026-07-20.md') not in window['files']
            assert str(root / 'group_memory_469117293_2026-07-20.md') in window['files']

            source = Path(weekly.__file__).read_text(encoding='utf-8')
            assert "WEEKLY_MEMORY_CORPUS_EXCLUDED_GROUP_IDS" not in source
            assert 'group_memory_retrieval_request' in source
            assert '不要把触发群/干部群当作语料边界' in source
            assert '禁止用进度截图 OCR 玩家名、未列出的群记忆、跨群常识或非候选用户资料生成群友画像' in source
        finally:
            weekly.get_qqmanager_group_memory_root = old_root
            weekly._weekly_allowed_group_ids = old_allowed


def test_member_portraits_context_is_owned_by_qqma_memory_retrieval():
    with tempfile.TemporaryDirectory() as td:
        old_group_root = weekly.get_qqmanager_group_memory_root
        try:
            root = Path(td)
            group_root = root / 'group_memory'
            group_root.mkdir()
            (group_root / 'group_memory_1072756612_2026-07-20.md').write_text(
                '\n'.join([
                    '# group_memory',
                    '### 2026-07-20 12:00',
                    '[user_id: 10001]',
                    '[sender_card: 技术佬]',
                    '持续复盘版本机制。',
                    '---',
                    '### 2026-07-20 12:01',
                    '[user_id: 10002]',
                    '[sender_card: 整活王]',
                    '把群聊气氛接起来。',
                    '---',
                    '### 2026-07-20 12:02',
                    '[user_id: 2267236706]',
                    '[sender_card: Alyx]',
                    '机器人回复不应成为画像候选。',
                ]),
                encoding='utf-8',
            )
            weekly.get_qqmanager_group_memory_root = lambda: group_root

            structured = weekly._structured_weekly_report_payload('2026-W30', '1072756612')
            packed = json.dumps(structured, ensure_ascii=False)

            assert 'member_profile_context' not in structured
            assert 'profile_items' not in packed

            source = Path(weekly.__file__).read_text(encoding='utf-8')
            assert source.count('画像上下文主路径') == 1
            assert 'QQMA 自己先从当前 group_memory 检索本周候选用户' in source
            assert 'AlyxInteractionRuntime 不提供预装候选用户或画像答案' in source
            assert '不能读取 legacy tags/notes/facts/interests' in source
        finally:
            weekly.get_qqmanager_group_memory_root = old_group_root


def test_final_report_only_selector_rejects_evidence_collage():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        try:
            weekly.STATE_BASE = Path(td)
            gid = '1072756612'
            wd = weekly.week_dir('2026-W30', gid)
            wd.mkdir(parents=True)
            collage = wd / 'weekly_report_collage.jpg'
            collage.write_bytes(b'evidence only')
            selected, filtered = weekly._select_final_report_image(gid, '2026-W30', [str(collage)])
            assert selected == ''
            assert filtered == []

            final_report = wd / 'final_report.jpg'
            final_report.write_bytes(b'formal report')
            selected, _ = weekly._select_final_report_image(gid, '2026-W30', [str(collage), str(final_report)])
            assert Path(selected).name == 'final_report.jpg'
        finally:
            weekly.STATE_BASE = old_state


def test_dynamic_content_schema_is_normalized_to_single_contract():
    content = weekly._weekly_dynamic_content_from_reply(
        '{"summary":"本周整体完成不错","topics":"bad","chat_quality_review":"bad"}',
        {
            'subgroups': [{'name': 'HHC-A', 'progress': '7/10', 'completed_rewards': 7, 'total_rewards': 10}],
            'group_memory_counters': {'message_count': 321, 'active_member_count': 45},
        },
        '2026-W30',
    )
    assert weekly._validate_weekly_dynamic_content(content) == []
    assert content['schema_version'] == 'weekly_report_content_v1'
    assert isinstance(content['topics'], list)
    assert isinstance(content['chat_quality_review'], dict)
    assert content['subgroups'][0]['name'] == 'HHC-A'
    assert [item['label'] for item in content['stats']] == ['消息数', '活跃成员', '关键词', '名场面']
    assert [item['value'] for item in content['stats'][:2]] == ['321', '45']


def test_weekly_chat_quality_dimensions_do_not_fallback_to_report_text():
    content = weekly._weekly_dynamic_content_from_reply(
        json.dumps({
            'summary': '本周总评',
            'topics': [{'title': '本周话题', 'summary': '热点摘要'}],
            'chat_quality_review': {'title': '聊天质量锐评', 'summary': ''},
            'report_text': '三、上周军团群热点\n1. 本周话题：热点摘要',
        }, ensure_ascii=False),
        {'subgroups': []},
        '2026-W31',
    )

    review = content['chat_quality_review']
    assert review['summary'].startswith('三、上周军团群热点')
    assert review['dimensions'] == []


def test_weekly_chat_quality_review_uses_plugin_dimensions_contract():
    content = weekly._weekly_dynamic_content_from_reply(
        json.dumps({
            'summary': '本周群聊很热闹',
            'topics': [
                {'title': '版本机制研讨', 'summary': '围绕版本变化和实战体验展开了较完整的讨论。', 'tags': ['版本'], 'heat': 0.7},
                {'title': '军团进度协调', 'summary': '干部和成员围绕周任务上传、奖励和统计口径反复对齐。', 'tags': ['军团'], 'heat': 0.3},
            ],
            'chat_quality_review': {
                'title': '聊天质量锐评',
                'subtitle': '一周群聊浓度观察',
                'summary': '主人，本周整体像一锅烧开的军团火锅，热闹但还算有料。',
                'dimensions': [
                    {'name': '版本机制', 'percentage': '62.5%', 'comment': '讨论有来有回，能从体验延伸到机制判断。'},
                    {'name': '周报协作', 'share': 0.375, 'summary': '上传和统计口径推动得很密集，质量取决于收口。'},
                ],
            },
        }, ensure_ascii=False),
        {'subgroups': []},
        '2026-W30',
    )

    review = content['chat_quality_review']
    assert review['title'] == '聊天质量锐评'
    assert review['subtitle'] == '一周群聊浓度观察'
    assert review['summary'].startswith('主人，本周整体')
    assert review['dimensions'] == [
        {'name': '版本机制', 'percentage': '62.5%', 'comment': '讨论有来有回，能从体验延伸到机制判断。'},
        {'name': '周报协作', 'percentage': '37.5%', 'comment': '上传和统计口径推动得很密集，质量取决于收口。'},
    ]

    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert '当前栏目：ChatQualityAnalyzer / 聊天质量锐评。' in source
    assert '优先使用前置栏目输出和结构元数据做综合判断' in source
    assert '由 QQMA 在同一 group_memory 范围内自行检索补齐质量维度证据' in source
    assert 'AlyxInteractionRuntime 不为本栏目预筛内容' in source
    assert '不要复述 TopicAnalyzer 的热点标题' in source
    assert '周报 Alyx 点评人格锚点来自 QQManagerAgent/SOUL.md' in source
    assert '像 Alyx 本喵在现场吐槽和撒娇' in source
    assert '禁止写成“作为AI/模型/助手”的自我说明' in source
    assert 'AstrBot 原插件 quality_v2_prompt 同一套任务结构和 Alyx 人格口吻' in source
    assert '符合 SOUL.md Alyx 主人格的犀利、幽默、毒舌或温情的点评' in source
    assert '语言要接地气，多用互联网黑话' in source
    assert 'comment 和总结 summary 可以非常具体和生动' in source
    assert '不要像 AI 报告' in source
    assert source.count('周报 Alyx 点评人格锚点') == 1
    assert source.count('AstrBot 原插件 quality_v2_prompt 同一套任务结构') == 1
    assert source.count('符合 SOUL.md Alyx 主人格的犀利、幽默、毒舌或温情的点评') == 1
    assert 'alyx_commentary' not in source
    assert 'Alyx点评' not in source
    assert '按话题质量和板块分布拆开点评' not in source
    assert 'Alyx点评板块必须按本周话题质量和内容板块动态分组' not in source
    assert "commentary.get('lead')" not in source
    assert "'整体氛围'" not in source
    assert "'内容质量'" not in source
    assert "'协作效率'" not in source

    schema = Path(weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'weekly_report_content_schema.json').read_text(encoding='utf-8')
    assert '"chat_quality_review"' in schema
    assert '"dimensions"' in schema
    assert '"alyx_commentary"' not in schema
    assert 'Alyx点评' not in schema
    assert '根据本周内容动态生成的抽象质量维度名' in schema
    assert '符合当前人格设定，犀利、幽默、毒舌或温情' in schema
    assert schema.count('符合当前人格设定，犀利、幽默、毒舌或温情') == 1
    assert '文风要犀利、自大、充满 Alyx 个性' not in schema
    assert '圣母式劝和' not in schema
    assert '不超过96字' in schema


def test_weekly_llm_text_budgets_match_renderer_boxes():
    long_portrait = '很会把军团话题接到实战细节里，也能在讨论降温时补一点轻松梗，让推进、复盘和气氛都保持在线。' * 3
    long_quote = '这是一段特别长的高能发言，里面包含大量铺垫、反转、吐槽和情绪，足够把固定气泡撑爆，所以必须在归一化阶段截断。' * 3
    long_comment = 'Alyx觉得这句属于本周名场面，离谱但有效，气氛直接被它点起来了。' * 3
    long_quality = '这类讨论信息密度很高，但也容易从复盘滑向重复争论，需要靠明确结论收束。' * 3
    content = weekly._weekly_dynamic_content_from_reply(
        json.dumps({
            'member_portraits': [{'name': '群友', 'tags': ['复盘'], 'summary': long_portrait}],
            'high_energy_quotes': [{'speaker': '群友', 'text': long_quote, 'context': long_comment, 'date': '2026-07-24'}],
            'chat_quality_review': {
                'title': '聊天质量锐评',
                'summary': long_quality,
                'dimensions': [{'name': '复盘浓度', 'percentage': 100, 'comment': long_quality}],
            },
        }, ensure_ascii=False),
        {'subgroups': []},
        '2026-W31',
    )

    portrait = content['member_portraits'][0]['summary']
    quote = content['high_energy_quotes'][0]
    review = content['chat_quality_review']
    assert len(portrait) <= weekly.WEEKLY_MEMBER_PORTRAIT_SUMMARY_MAX_CHARS
    assert len(quote['text']) <= weekly.WEEKLY_HIGH_ENERGY_QUOTE_TEXT_MAX_CHARS
    assert len(quote['comment']) <= weekly.WEEKLY_HIGH_ENERGY_QUOTE_COMMENT_MAX_CHARS
    assert len(review['summary']) <= weekly.WEEKLY_CHAT_QUALITY_SUMMARY_MAX_CHARS
    assert len(review['dimensions'][0]['comment']) <= weekly.WEEKLY_CHAT_QUALITY_DIMENSION_COMMENT_MAX_CHARS
    assert 'context' not in quote

    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert 'WEEKLY_MEMBER_PORTRAIT_SUMMARY_MAX_CHARS' in source
    assert 'WEEKLY_HIGH_ENERGY_QUOTE_COMMENT_MAX_CHARS' in source


def test_weekly_top_stats_use_template_counter_labels_once():
    content = weekly._weekly_dynamic_content_from_reply(
        json.dumps({
            'stats': [
                {'label': '已提交分团', 'value': '5/6'},
                {'label': '消息数', 'value': '888'},
                {'label': '活跃成员', 'value': '66'},
                {'label': '关键词', 'value': '14'},
                {'label': '名场面', 'value': '4'},
            ],
            'topics': [{'title': '热点', 'summary': '摘要', 'tags': ['军团', '活动']}],
            'high_energy_quotes': [{'speaker': 'Alyx', 'text': '高能'}],
        }, ensure_ascii=False),
        {'subgroups': []},
        '2026-W30',
    )
    labels = [item['label'] for item in content['stats']]
    assert labels == ['消息数', '活跃成员', '关键词', '名场面']
    assert [item['value'] for item in content['stats']] == ['888', '66', '14', '4']
    assert '已提交分团' not in labels


def test_dynamic_renderer_uses_clean_public_report_surface():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_wai_service = weekly._WAI_SERVICE
        old_paste_asset = weekly._paste_weekly_asset
        used_assets: list[str] = []
        try:
            weekly.STATE_BASE = Path(td)
            weekly.configure_wai_service(None)

            def record_asset(canvas, name, box, *args, **kwargs):
                used_assets.append(str(name))
                return old_paste_asset(canvas, name, box, *args, **kwargs)

            weekly._paste_weekly_asset = record_asset
            content = {
                'schema_version': 'weekly_report_content_v1',
                'week_id': '2026-W30',
                'title': '2026年30周军团周报',
                'summary': '本周测试总评，验证正式发布图只展示周报内容。',
                'stats': [{'label': '已提交分团', 'value': '1/1', 'tone': 'blue', 'icon': 'progress'}],
                'subgroups': [{'name': 'HHC-A', 'progress': '7/10', 'completed_rewards': 7, 'total_rewards': 10}],
                'topics': [{'title': '测试热点', 'summary': '热点摘要', 'tags': ['军团']}],
                'member_portraits': [{'name': 'LeonYellow', 'tags': ['管理'], 'summary': '推进周报质量。'}],
                'high_energy_quotes': [{'speaker': 'Alyx', 'text': '长图要稳定、动态、可验证喵。', 'date': '2026-07-24'}],
                'chat_quality_review': {'title': '聊天质量锐评', 'summary': '正式图只展示周报内容，不展示内部证据路径。'},
                'alyx_illustration': {'required': True, 'fresh_each_report': True, 'prompt': '周报插图', 'placement': 'hero'},
                'confidence': 1.0,
                'reason': 'test',
            }
            out = weekly._render_weekly_dynamic_report(
                '2026-W30',
                '1072756612',
                json.dumps(content, ensure_ascii=False),
                {'subgroups': content['subgroups']},
                str(Path(td) / 'weekly_report_collage.jpg'),
            )
            image = Image.open(out)
            assert Path(out).name == 'final_report.jpg'
            assert image.size[0] == 1080
            assert image.size[1] >= 1200
            assert any(name.startswith('section_header_') for name in used_assets)
            assert any(name.startswith('washi_tape_') for name in used_assets)
            assert 'section_panel_stats.png' in used_assets
            assert 'section_panel_heat.png' in used_assets
            assert 'section_panel_subgroups.png' in used_assets
            assert 'section_panel_commentary.png' in used_assets
            assert 'weekly_heat_frame_blank.png' in used_assets
            assert 'chart_bar_frame_blank.png' not in used_assets
            assert 'weekly_panel_frame_blank.png' not in used_assets
            assert 'page_panel_frame_blank.png' not in used_assets
            assert 'topic_card_blank.png' in used_assets
            assert any(name.startswith('portrait_card_blank_') for name in used_assets)
            assert any(name.startswith('quote_bubble_') for name in used_assets)
            assert 'footer_link_chips_blank.png' not in used_assets
            assert 'weekly_commentary_panel_blank.png' not in used_assets
            assert 'commentary_panel_blank.png' not in used_assets
        finally:
            weekly.STATE_BASE = old_state
            weekly.configure_wai_service(old_wai_service)
            weekly._paste_weekly_asset = old_paste_asset


def test_weekly_alyx_top_and_commentary_images_have_separate_safe_assets():
    assert weekly.WEEKLY_ALYX_HERO_IMAGE.name == 'alyx_weekly_header_expression.png'
    assert weekly.WEEKLY_ALYX_HERO_IMAGE.exists()
    assert weekly.WEEKLY_ALYX_COMMENTARY_IMAGE.name == 'alyx_weekly_commentary_sitting.png'
    assert weekly.WEEKLY_ALYX_COMMENTARY_IMAGE.exists()
    assert weekly.WEEKLY_ALYX_HERO_IMAGE != weekly.WEEKLY_ALYX_COMMENTARY_IMAGE
    assert weekly.WEEKLY_ALYX_HERO_IMAGE.name != 'alyx_weekly_hero_sticker_image2.png'
    assert weekly.WEEKLY_ALYX_HERO_IMAGE.name != 'alyx_weekly_hero_reference_sticker.png'
    assert weekly.WEEKLY_ALYX_COMMENTARY_IMAGE.name != 'alyx_weekly_hero_image2.png'
    for path in (weekly.WEEKLY_ALYX_HERO_IMAGE, weekly.WEEKLY_ALYX_COMMENTARY_IMAGE):
        with Image.open(path) as image:
            assert image.size[0] >= 768
            assert image.size[1] >= 768


def test_weekly_section_panels_use_unique_image_assets():
    manifest = json.loads((weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'manifest.json').read_text(encoding='utf-8'))
    manifest_files = {str(item.get('file') or '') for item in list(manifest.get('assets') or []) if isinstance(item, dict)}
    expected = {
        'section_panel_stats.png',
        'section_panel_heat.png',
        'section_panel_subgroups.png',
        'section_panel_commentary.png',
    }

    assert expected.issubset(set(weekly.WEEKLY_SECTION_PANEL_ASSETS.values()))
    assert len(set(weekly.WEEKLY_SECTION_PANEL_ASSETS.values())) >= 7
    assert all((weekly.WEEKLY_REPORT_ASSET_ROOT / name).exists() for name in expected)
    assert all(f'assets/{name}' in manifest_files for name in expected)


def test_dynamic_renderer_places_larger_alyx_illustration_boxes():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_paste = weekly._paste_weekly_alyx_illustration
        boxes: list[tuple[int, int, int, int]] = []
        try:
            weekly.STATE_BASE = Path(td)

            def record_alyx_box(canvas, image_path, box):
                boxes.append(tuple(box))
                return True

            weekly._paste_weekly_alyx_illustration = record_alyx_box
            content = {
                'schema_version': 'weekly_report_content_v1',
                'week_id': '2026-W30',
                'title': '2026年30周军团周报',
                'summary': '本周测试总评。',
                'stats': [],
                'subgroups': [],
                'topics': [],
                'member_portraits': [],
                'high_energy_quotes': [],
                'chat_quality_review': {'title': '聊天质量锐评', 'summary': '群聊质量锐评测试。'},
                'alyx_illustration': {'required': True, 'fresh_each_report': True, 'prompt': '周报插图', 'placement': 'hero'},
                'confidence': 1.0,
                'reason': 'test',
            }
            weekly._render_weekly_dynamic_report(
                '2026-W30',
                '1072756612',
                json.dumps(content, ensure_ascii=False),
                {},
                str(Path(td) / 'weekly_report_collage.jpg'),
            )
        finally:
            weekly.STATE_BASE = old_state
            weekly._paste_weekly_alyx_illustration = old_paste

    assert len(boxes) >= 2
    hero_box, commentary_box = boxes[0], boxes[-1]
    assert hero_box[2] - hero_box[0] == weekly.WEEKLY_ALYX_HERO_BOX_WIDTH
    assert hero_box[3] - hero_box[1] >= 170
    assert hero_box[1] < 140
    assert commentary_box[2] - commentary_box[0] == weekly.WEEKLY_ALYX_COMMENTARY_BOX_WIDTH
    assert commentary_box[3] - commentary_box[1] == weekly.WEEKLY_ALYX_COMMENTARY_BOX_HEIGHT
    assert all((box[2] - box[0], box[3] - box[1]) not in {(216, 70), (188, 176)} for box in boxes)


def test_weekly_renderer_does_not_use_residual_starline_asset():
    manifest = json.loads((weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'manifest.json').read_text(encoding='utf-8'))
    manifest_files = {str(item.get('file') or '') for item in list(manifest.get('assets') or []) if isinstance(item, dict)}
    source = Path(weekly.__file__).read_text(encoding='utf-8')

    assert 'assets/extra_divider_starline.png' not in manifest_files
    assert "'extra_divider_starline.png'" not in source


def test_dynamic_renderer_uses_weekly_topic_wording_not_daily_or_24h():
    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert "'本周活跃热度'" in source
    assert "section_header('本周话题', 'orange', asset_key='topics')" in source
    assert "'24H 活跃热度'" not in source
    assert "section_header('今日话题', 'orange')" not in source
    assert "section_header('上周热点', 'orange')" not in source
    assert "weekly_heat_frame_blank.png" in source
    assert "chart_bar_frame_blank.png" not in source
    assert "'weekly_panel_frame_blank.png'" not in source
    assert "page_panel_frame_blank.png" not in source
    assert 'footer_link_chips_blank.png' not in source
    assert "weekly_commentary_panel_blank.png" not in source
    assert "'commentary_panel_blank.png'" not in source
    assert "_draw_weekly_notebook_background" in source


def test_dynamic_renderer_uses_reference_notebook_rhythm_assets():
    manifest = json.loads((weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'manifest.json').read_text(encoding='utf-8'))
    manifest_files = {str(item.get('file') or '') for item in list(manifest.get('assets') or []) if isinstance(item, dict)}
    source = Path(weekly.__file__).read_text(encoding='utf-8')

    assert weekly._weekly_layout_int('section_spacing', 0) >= 36
    assert weekly._weekly_section_panel_padding() >= 30
    assert not hasattr(weekly, 'WEEKLY_FOOTER_PANEL_ASSET')
    assert 'assets/footer_link_chips_blank.png' not in manifest_files
    assert "line_gap=12, max_lines=4" in source
    assert 'card_h3 = 198' in source


def test_dynamic_renderer_ends_at_alyx_commentary_without_footer_section():
    source = Path(weekly.__file__).read_text(encoding='utf-8')
    canvas = Image.new('RGBA', (1080, 1600), 'white')
    draw = ImageDraw.Draw(canvas)

    sections = weekly._weekly_dynamic_section_heights(
        draw,
        width=1080,
        margin=44,
        section_gap=40,
        stats=[],
        subgroups=[],
        topics=[],
        portraits=[],
        quotes=[],
        chat_quality_review={'summary': '以 Alyx 锐评结尾。'},
        alyx_image_path='',
        hero_title='测试周报',
        hero_summary='测试摘要',
    )

    assert sections[-1]['key'] == 'commentary'
    assert all(section['key'] != 'footer' for section in sections)
    assert "sections.append({'key': 'footer'" not in source


def test_dynamic_renderer_wraps_each_major_section_in_its_own_panel():
    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert 'def begin_section_panel(body_height: int, tone: str = ' in source
    assert '_draw_weekly_independent_panel(' in source
    for label in ('数据概览', '本周活跃热度', '分团进度', '本周话题', '群友画像', '高能发言', '聊天质量锐评'):
        assert label in source
    assert source.count('begin_section_panel(') >= 8
    assert '_weekly_section_panel_height(' in source


def test_dynamic_renderer_measures_sections_before_canvas_height():
    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert '_weekly_dynamic_section_heights(' in source
    assert 'section_heights = _weekly_dynamic_section_heights(' in source
    assert 'measured_height = 56 + sum(int(section.get' in source
    assert 'measured_height = 500' not in source

    probe = Image.new('RGBA', (1080, 100), (253, 251, 247))
    draw = ImageDraw.Draw(probe)
    kwargs = {
        'draw': draw,
        'width': 1080,
        'margin': 44,
        'section_gap': 28,
        'stats': [],
        'topics': [],
        'portraits': [],
        'quotes': [],
        'chat_quality_review': {},
        'alyx_image_path': '',
        'body_font': weekly._weekly_font(23),
    }
    one_group = weekly._weekly_dynamic_section_heights(subgroups=[{'name': 'HHC-A', 'progress': '1/10'}], **kwargs)
    many_groups = weekly._weekly_dynamic_section_heights(subgroups=[{'name': f'HHC-{idx}', 'progress': '1/10'} for idx in range(12)], **kwargs)
    one_height = sum(int(section.get('height') or 0) for section in one_group)
    many_height = sum(int(section.get('height') or 0) for section in many_groups)
    assert many_height > one_height


def test_weekly_member_portraits_are_summary_cards_not_quote_evidence():
    content = weekly._normalize_weekly_dynamic_content(
        {
            'schema_version': 'weekly_report_content_v1',
            'week_id': '2026-W30',
            'title': '测试周报',
            'summary': '总评',
            'member_portraits': [
                {
                    'user_id': '534612161',
                    'name': 'LeonYellow',
                    'tags': ['管理', '推进', '第三标签'],
                    'summary': '执行导向，关注模板质量和验证闭环；代表内容：去掉图中这三个元素',
                    'evidence': '曾说：去掉图中这三个元素',
                },
                {
                    'user_id': '123',
                    'name': 'TagRepeater',
                    'tags': ['情报雷达', '日常气氛'],
                    'summary': '上周发言 135 条，主要参与 情报雷达、日常气氛',
                }
            ],
        },
        {'subgroups': []},
        '2026-W30',
    )
    portrait = content['member_portraits'][0]
    assert portrait == {
        'user_id': '534612161',
        'name': 'LeonYellow',
        'tags': ['管理', '推进'],
        'summary': '执行导向，关注模板质量和验证闭环',
    }
    assert content['member_portraits'][1]['summary'] == ''

    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert 'summary 必须写成不超过' in source
    assert '禁止复读标签' in source
    assert '禁止写“上周发言X条/主要参与X/Y”这种统计说明' in source
    assert '经常把话题接热' in source
    assert '"member_portraits":[{"user_id":"可空","name":"群友名","tags":["高活跃"],"summary":"画像短句","evidence":"依据摘要"}]' not in source

    schema = Path(weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'weekly_report_content_schema.json').read_text(encoding='utf-8')
    assert '总结性画像文案' in schema
    assert '不超过72字' in schema
    assert '不要复读标签' in schema
    assert '不要写上周发言X条/主要参与X/Y' in schema
    assert '"evidence"' not in schema


def test_weekly_topic_heat_values_do_not_expand_to_24h_slots():
    topics = [
        {'title': '低热话题', 'summary': '短摘要', 'tags': ['军团'], 'heat': 0.2},
        {'title': '高热话题', 'summary': '长摘要' * 20, 'tags': ['版本', '活动'], 'heat': 9},
    ]
    values = [weekly._weekly_topic_heat_value(item, idx) for idx, item in enumerate(topics)]
    assert values == [2, 9]
    assert len(values) == len(topics)


def test_weekly_group_memory_counters_count_messages_and_non_bot_members():
    with tempfile.TemporaryDirectory() as td:
        memory_file = Path(td) / 'group_memory_1072756612_2026-07-20.md'
        memory_file.write_text(
            '# group_memory\n\n'
            '### 2026-07-20 10:00\n[user_id: 111]\n\nhello\n\n---\n\n'
            '### 2026-07-20 10:01\n[user_id: 2267236706]\n\nbot\n\n---\n\n'
            '### 2026-07-20 10:02\n[user_id: 222]\n\nworld\n\n---\n',
            encoding='utf-8',
        )
        counters = weekly._weekly_group_memory_counters({'files': [str(memory_file)]})
    assert counters == {'message_count': 3, 'active_member_count': 2}


def test_weekly_memory_corpus_keeps_allowed_groups_when_no_current_group_is_requested():
    old_allowed = weekly._weekly_allowed_group_ids
    old_memory_root = weekly.get_qqmanager_group_memory_root
    try:
        weekly._weekly_allowed_group_ids = lambda: {'1072756612', '111840729'}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            weekly.get_qqmanager_group_memory_root = lambda: root
            (root / 'group_memory_1072756612_2026-07-20.md').write_text('included main group', encoding='utf-8')
            (root / 'group_memory_111840729_2026-07-20.md').write_text('included', encoding='utf-8')
            window = weekly._weekly_group_memory_window('2026-W31')

        assert 'group_id' not in window
        assert window['group_ids'] == ['1072756612', '111840729']
        assert any('group_memory_1072756612_' in path for path in window['files'])
        assert any('group_memory_111840729_' in path for path in window['files'])
    finally:
        weekly._weekly_allowed_group_ids = old_allowed
        weekly.get_qqmanager_group_memory_root = old_memory_root


def test_weekly_group_memory_daily_activity_keeps_full_7_day_window():
    with tempfile.TemporaryDirectory() as td:
        memory_file = Path(td) / 'group_memory_1072756612_2026-07-20.md'
        memory_file.write_text(
            '# group_memory\n\n'
            '### 2026-07-20 10:00\n[user_id: 111]\n\nhello\n\n---\n\n'
            '### 2026-07-20 10:01\n[user_id: 222]\n\nworld\n\n---\n',
            encoding='utf-8',
        )
        rows = weekly._weekly_group_memory_daily_activity({
            'start_date': '2026-07-20',
            'end_date': '2026-07-26',
            'files': [str(memory_file)],
        })

    assert [row['date'] for row in rows] == [
        '2026-07-20', '2026-07-21', '2026-07-22', '2026-07-23', '2026-07-24', '2026-07-25', '2026-07-26'
    ]
    assert rows[0]['message_count'] == 2
    assert rows[0]['active_member_count'] == 2
    assert all(row['message_count'] == 0 for row in rows[1:])


def test_dynamic_renderer_delegates_to_plugin_template_contract():
    assert weekly._weekly_layout_int('canvas_width', 0) == 1080
    contract = weekly._weekly_layout_contract()
    assert contract.get('strategy') == 'plugin_reference_template_slot_renderer'
    assert contract.get('layout_engine', {}).get('measure_first') is True
    assert 'parallel renderer branch outside weekly_report_plugin_template' in contract.get('layout_engine', {}).get('forbidden', [])
    assert weekly._render_weekly_dynamic_report is not weekly._render_weekly_plugin_template_report


def test_qqma_json_reply_wait_ignores_interim_status_until_schema_json():
    calls = {'count': 0}
    old_post = weekly._post_worker_json
    try:
        def fake_post_worker_json(url, payload, timeout_seconds=20):
            calls['count'] += 1
            if calls['count'] == 1:
                return {'outputs': [{'id': 'status-1', 'text': '我已确认语料量，正在整理热点。'}]}
            return {'outputs': [{'id': 'json-1', 'text': json.dumps({
                'schema_version': 'weekly_report_content_v1',
                'week_id': '2026-W31',
                'title': '2026年31周军团周报',
                'summary': '本周数据覆盖 7/20-7/26。',
                'stats': [],
                'subgroups': [],
                'topics': [{'title': '热点', 'summary': '正文板块不能丢', 'tags': ['周报']}],
                'member_portraits': [],
                'high_energy_quotes': [],
                'chat_quality_review': {'title': '聊天质量锐评', 'summary': '等到正式 JSON 再渲染。'},
                'alyx_illustration': {'required': True, 'fresh_each_report': True, 'prompt': 'Alyx', 'placement': 'hero'},
                'confidence': 0.9,
                'reason': 'test',
            }, ensure_ascii=False)}]}

        weekly._post_worker_json = fake_post_worker_json
        reply = weekly._resolve_qqma_json_reply(
            {'reply_suppressed': True, 'session_key': 'weekly-test'},
            submitted_after_ms=1234,
            timeout_seconds=2,
            event_prefix='weekly_qqma_summary_test',
        )
        parsed = weekly._parse_qqma_weekly_json(reply)
        assert parsed['schema_version'] == 'weekly_report_content_v1'
        assert parsed['topics'][0]['title'] == '热点'
    finally:
        weekly._post_worker_json = old_post


def test_qqma_json_reply_wait_does_not_return_interim_status_on_timeout():
    old_post = weekly._post_worker_json
    try:
        weekly._post_worker_json = lambda url, payload, timeout_seconds=20: {
            'outputs': [{'id': 'status-1', 'text': '我已确认语料量，正在整理热点。'}],
        }
        reply = weekly._resolve_qqma_json_reply(
            {'reply_suppressed': True, 'session_key': 'weekly-test'},
            submitted_after_ms=1234,
            timeout_seconds=1,
            event_prefix='weekly_qqma_summary_test',
        )
        assert reply == ''
    finally:
        weekly._post_worker_json = old_post


def test_weekly_qqma_summary_timeout_budget_is_300_seconds():
    assert weekly.WEEKLY_QQMA_SUMMARY_TIMEOUT_SECONDS == 300
    assert 'member_portraits' in weekly.WEEKLY_QQMA_LONG_ANALYZER_SECTIONS

    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert 'WEEKLY_QQMA_LONG_ANALYZER_SECTIONS' in source
    assert 'timeout = WEEKLY_QQMA_SUMMARY_TIMEOUT_SECONDS' in source
    assert 'timeout_seconds=timeout' in source
    assert 'timeout_seconds=180, event_prefix=\'weekly_qqma_summary\'' not in source


if __name__ == '__main__':
    test_followup_prompt_appended_once()
    test_qqma_turn_policy_is_owned_by_weekly_plugin()
    test_main_group_id_uses_single_weekly_report_config_owner()
    test_snowluma_album_upload_transfers_original_local_bytes()
    test_snowluma_album_upload_preserves_remote_sources_and_rejects_missing_local_file()
    test_forward_uploads_stored_long_image_to_main_group_album()
    test_forward_uses_album_upload_without_text_or_image_send_fallbacks()
    test_forward_accepts_materialized_final_report_after_reopen()
    test_weekly_image_send_unknown_delivery_is_not_success()
    test_non_at_resend_weekly_report_long_image_reaches_weekly_plugin()
    test_final_generation_status_preserves_analyzer_cache()
    test_commentary_categories_do_not_fallback_to_topics()
    test_high_energy_quotes_use_dedicated_panel_without_synthetic_blank_rows()
    test_high_energy_quote_bubble_tail_targets_avatar_center()
    test_weekly_summary_reuses_cached_analyzer_sections_after_restart()
    test_settlement_command_requires_finalized_report_and_passes_effective_validation()
    test_settlement_accepts_materialized_final_report_after_reopen()
    test_latest_subgroup_submission_owns_structured_payload_collage_and_settlement()
    test_weekly_memory_window_uses_weekly_report_enabled_groups_for_member_portraits()
    test_final_report_only_selector_rejects_evidence_collage()
    test_dynamic_content_schema_is_normalized_to_single_contract()
    test_weekly_top_stats_use_template_counter_labels_once()
    test_weekly_llm_text_budgets_match_renderer_boxes()
    test_dynamic_renderer_uses_clean_public_report_surface()
    test_weekly_section_panels_use_unique_image_assets()
    test_dynamic_renderer_uses_weekly_topic_wording_not_daily_or_24h()
    test_dynamic_renderer_measures_sections_before_canvas_height()
    test_weekly_member_portraits_are_summary_cards_not_quote_evidence()
    test_weekly_topic_heat_values_do_not_expand_to_24h_slots()
    test_weekly_group_memory_counters_count_messages_and_non_bot_members()
    test_weekly_memory_corpus_keeps_allowed_groups_when_no_current_group_is_requested()
    test_weekly_group_memory_daily_activity_keeps_full_7_day_window()
    test_dynamic_renderer_delegates_to_plugin_template_contract()
    test_qqma_json_reply_wait_ignores_interim_status_until_schema_json()
    test_qqma_json_reply_wait_does_not_return_interim_status_on_timeout()
    test_weekly_qqma_summary_timeout_budget_is_300_seconds()
    print('ok')
