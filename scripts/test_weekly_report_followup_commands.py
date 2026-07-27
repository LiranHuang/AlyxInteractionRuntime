#!/usr/bin/env python3
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

from qq_agent_service.skills import weekly_legion_report as weekly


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


def test_main_group_id_uses_single_weekly_report_config_owner():
    old_cfg = weekly._load_qqagent_cfg
    old_allowed = weekly._weekly_allowed_group_ids
    try:
        weekly._weekly_allowed_group_ids = lambda: {'1072756612'}
        weekly._load_qqagent_cfg = lambda: {'weekly_report': {
            'main_group_id': '111840729',
            'target_main_group_id': '469117293',
            'forward_main_group_id': '894271601',
        }}
        assert weekly._weekly_main_group_id() == '111840729'

        weekly._load_qqagent_cfg = lambda: {'weekly_report': {
            'target_main_group_id': '469117293',
            'forward_main_group_id': '894271601',
        }}
        assert weekly._weekly_main_group_id() == '1072756612'
    finally:
        weekly._load_qqagent_cfg = old_cfg
        weekly._weekly_allowed_group_ids = old_allowed


def test_forward_uses_stored_report_text_without_followup_prompt():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_main_group = weekly._weekly_main_group_id
        old_mixed = weekly.send_group_mixed_text_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly._weekly_main_group_id = lambda: '469117293'
            sent = []
            weekly.send_group_mixed_text_image = lambda group_id, text, image, **kw: sent.append((group_id, text, image, kw)) or {'success': True}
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
            assert '已将本周汇报内容和长图转发到主群 469117293' in result
            assert sent and sent[0][0] == '469117293'
            assert sent[0][1] == '周报正文'
            assert '结算本周功勋奖励' not in sent[0][1]
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly._weekly_main_group_id = old_main_group
            weekly.send_group_mixed_text_image = old_mixed


def test_forward_requires_mixed_text_image_send():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_current_week = weekly.current_week_id
        old_is_feature = weekly.is_feature_enabled
        old_role = weekly.is_leader_or_above
        old_main_group = weekly._weekly_main_group_id
        old_mixed = weekly.send_group_mixed_text_image
        old_text = weekly.send_group_text
        old_image = weekly.send_group_image
        try:
            weekly.STATE_BASE = Path(td)
            weekly.current_week_id = lambda now=None: '2026-W21'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_leader_or_above = lambda user_id: True
            weekly._weekly_main_group_id = lambda: '469117293'
            calls = {'mixed': 0, 'text': 0, 'image': 0}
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
            assert '转发到主群失败喵' in result
            assert calls == {'mixed': 1, 'text': 0, 'image': 0}
        finally:
            weekly.STATE_BASE = old_state
            weekly.current_week_id = old_current_week
            weekly.is_feature_enabled = old_is_feature
            weekly.is_leader_or_above = old_role
            weekly._weekly_main_group_id = old_main_group
            weekly.send_group_mixed_text_image = old_mixed
            weekly.send_group_text = old_text
            weekly.send_group_image = old_image


def test_status_command_resolves_pending_images_before_summary():
    old_current_week = weekly.current_week_id
    old_is_feature = weekly.is_feature_enabled
    old_role = weekly.is_deputy_or_above
    old_resolve = weekly._resolve_pending_images
    old_status = weekly._status_text
    try:
        weekly.current_week_id = lambda now=None: '2026-W30'
        weekly.is_feature_enabled = lambda group_id, feature: True
        weekly.is_deputy_or_above = lambda user_id: True
        resolved_items = [{
            'subgroup': 'HHC-B',
            'download_status': 'downloaded',
            'image_validation': {'is_valid': True, 'detected_progress': '4/10'},
        }]
        calls = {}

        def fake_resolve(week_id, group_id, force_revalidate=False):
            calls['resolve'] = (week_id, group_id, force_revalidate)
            return {'items': resolved_items, 'pending_download_count': 0}

        def fake_status(week_id=None, group_id=None, resolved_items=None, pending_download_count=None):
            calls['status'] = (week_id, group_id, resolved_items, pending_download_count)
            return 'resolved weekly status'

        weekly._resolve_pending_images = fake_resolve
        weekly._status_text = fake_status

        result = weekly.try_handle('查看本周汇报状态', _mentioned_ctx('469117293'))

        assert result == 'resolved weekly status'
        assert calls['resolve'] == ('2026-W30', '469117293', False)
        assert calls['status'] == ('2026-W30', '469117293', resolved_items, 0)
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


def test_latest_subgroup_submission_owns_structured_payload_collage_and_settlement():
    from PIL import Image

    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_memory_window = weekly._weekly_group_memory_window
        old_subgroups = weekly._load_subgroups
        old_allowed = weekly._allowed_subgroup_names
        try:
            weekly.STATE_BASE = Path(td)
            weekly._weekly_group_memory_window = lambda week_id, group_id, days=7: {
                'group_id': group_id,
                'group_ids': [group_id],
                'root': td,
                'start_date': '2026-07-13',
                'end_date': '2026-07-19',
                'groups': [{'group_id': group_id, 'files': []}],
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
        '{"summary":"本周整体完成不错","topics":"bad","alyx_commentary":"bad"}',
        {
            'subgroups': [{'name': 'HHC-A', 'progress': '7/10', 'completed_rewards': 7, 'total_rewards': 10}],
            'group_memory_counters': {'message_count': 321, 'active_member_count': 45},
        },
        '2026-W30',
    )
    assert weekly._validate_weekly_dynamic_content(content) == []
    assert content['schema_version'] == 'weekly_report_content_v1'
    assert isinstance(content['topics'], list)
    assert isinstance(content['alyx_commentary'], dict)
    assert content['subgroups'][0]['name'] == 'HHC-A'
    assert [item['label'] for item in content['stats']] == ['消息数', '活跃成员', '关键词', '名场面']
    assert [item['value'] for item in content['stats'][:2]] == ['321', '45']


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
        old_generator = weekly.WEEKLY_ALYX_IMAGE_GENERATOR
        old_paste_asset = weekly._paste_weekly_asset
        used_assets: list[str] = []
        try:
            weekly.STATE_BASE = Path(td)
            weekly.WEEKLY_ALYX_IMAGE_GENERATOR = Path(td) / 'missing_generate_image.py'

            def record_asset(canvas, name, box):
                used_assets.append(str(name))
                return old_paste_asset(canvas, name, box)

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
                'alyx_commentary': {'title': 'Alyx点评', 'text': '正式图只展示周报内容，不展示内部证据路径。', 'mood': 'focused'},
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
            assert not any(name.startswith('section_header_') for name in used_assets)
            assert any(name.startswith('washi_tape_') for name in used_assets)
            assert 'weekly_heat_frame_blank.png' in used_assets
            assert 'chart_bar_frame_blank.png' not in used_assets
            assert 'weekly_panel_frame_blank.png' in used_assets
            assert 'page_panel_frame_blank.png' not in used_assets
            assert 'topic_card_blank.png' in used_assets
            assert any(name.startswith('portrait_card_blank_') for name in used_assets)
            assert any(name.startswith('quote_bubble_') for name in used_assets)
            assert 'footer_link_chips_blank.png' not in used_assets
            assert 'weekly_commentary_panel_blank.png' in used_assets
            assert 'commentary_panel_blank.png' not in used_assets
        finally:
            weekly.STATE_BASE = old_state
            weekly.WEEKLY_ALYX_IMAGE_GENERATOR = old_generator
            weekly._paste_weekly_asset = old_paste_asset


def test_dynamic_renderer_uses_weekly_topic_wording_not_daily_or_24h():
    source = Path(weekly.__file__).read_text(encoding='utf-8')
    assert "'本周活跃热度'" in source
    assert "section_header('本周话题', 'orange')" in source
    assert "'24H 活跃热度'" not in source
    assert "section_header('今日话题', 'orange')" not in source
    assert "section_header('上周热点', 'orange')" not in source
    assert "weekly_heat_frame_blank.png" in source
    assert "chart_bar_frame_blank.png" not in source
    assert "weekly_panel_frame_blank.png" in source
    assert "page_panel_frame_blank.png" not in source
    assert "footer_link_chips_blank.png" not in source
    assert "weekly_commentary_panel_blank.png" in source
    assert "'commentary_panel_blank.png'" not in source
    assert "Introduction to Skeb" not in source
    assert "GitHub Repo" not in source
    assert "LLM Token 预算" not in source
    assert "_draw_weekly_notebook_background" in source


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
        'commentary': {},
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
    assert 'summary 必须写成自然的总结性画像文案' in source
    assert '禁止复读标签' in source
    assert '禁止写“上周发言X条/主要参与X/Y”这种统计说明' in source
    assert '经常把话题接热' in source
    assert '"member_portraits":[{"user_id":"可空","name":"群友名","tags":["高活跃"],"summary":"画像短句","evidence":"依据摘要"}]' not in source

    schema = Path(weekly.WEEKLY_REPORT_PLUGIN_ROOT / 'weekly_report_content_schema.json').read_text(encoding='utf-8')
    assert '总结性画像文案' in schema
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


def test_dynamic_renderer_delegates_to_plugin_template_contract():
    assert weekly._weekly_layout_int('canvas_width', 0) == 1080
    contract = weekly._weekly_layout_contract()
    assert contract.get('strategy') == 'plugin_reference_template_slot_renderer'
    assert contract.get('layout_engine', {}).get('measure_first') is True
    assert 'parallel renderer branch outside weekly_report_plugin_template' in contract.get('layout_engine', {}).get('forbidden', [])
    assert weekly._render_weekly_dynamic_report is not weekly._render_weekly_plugin_template_report


if __name__ == '__main__':
    test_followup_prompt_appended_once()
    test_main_group_id_uses_single_weekly_report_config_owner()
    test_forward_uses_stored_report_text_without_followup_prompt()
    test_forward_requires_mixed_text_image_send()
    test_settlement_command_requires_finalized_report_and_passes_effective_validation()
    test_latest_subgroup_submission_owns_structured_payload_collage_and_settlement()
    test_final_report_only_selector_rejects_evidence_collage()
    test_dynamic_content_schema_is_normalized_to_single_contract()
    test_weekly_top_stats_use_template_counter_labels_once()
    test_dynamic_renderer_uses_clean_public_report_surface()
    test_dynamic_renderer_uses_weekly_topic_wording_not_daily_or_24h()
    test_dynamic_renderer_measures_sections_before_canvas_height()
    test_weekly_member_portraits_are_summary_cards_not_quote_evidence()
    test_weekly_topic_heat_values_do_not_expand_to_24h_slots()
    test_weekly_group_memory_counters_count_messages_and_non_bot_members()
    test_dynamic_renderer_delegates_to_plugin_template_contract()
    print('ok')
