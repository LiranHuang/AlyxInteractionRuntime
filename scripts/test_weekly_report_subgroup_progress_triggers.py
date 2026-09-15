#!/usr/bin/env python3
from __future__ import annotations

import tempfile
from pathlib import Path

from plugins.non_at_business import runtime as non_at_group_commands
from plugins.weekly_legion_report import runtime as weekly


def _ctx(text: str, *, image: bool = False, mention: bool = False) -> dict:
    media = {'images': [{'file_id': 'img-file-1', 'url': 'file:///tmp/fake.jpg'}]} if image else {}
    segments = []
    if mention:
        segments.append({'type': 'at', 'data': {'qq': '2267236706'}})
    if image:
        segments.append({'type': 'image', 'data': {'file_id': 'img-file-1', 'url': 'file:///tmp/fake.jpg'}})
    raw_text = f'@Alyx {text}'.strip() if mention else text
    return {
        'scene': 'group',
        'group_id': '1072756612',
        'user_id': '534612161',
        'content': text,
        'raw_text': raw_text,
        'has_bot_mention': mention,
        'message_id': f'msg-{raw_text or "image"}',
        'media': media,
        'message_segments': segments,
    }


def test_direct_subgroup_progress_requires_explicit_at():
    old_feature = weekly.is_feature_enabled
    old_deputy = weekly.is_deputy_or_above
    try:
        weekly.is_feature_enabled = lambda group_id, feature: True
        weekly.is_deputy_or_above = lambda user_id: True
        for text in ['A团进度', '总部进度', '帮我添加V团进度']:
            assert weekly.is_direct_weekly_subgroup_upload_command(text, text, [])
            assert weekly.try_handle(text, _ctx(text)) is None
            routed = non_at_group_commands.route(text, _ctx(text))
            assert not (routed and routed.get('non_at_handler') == 'weekly_control')
    finally:
        weekly.is_feature_enabled = old_feature
        weekly.is_deputy_or_above = old_deputy


def test_direct_subgroup_progress_prompts_for_image_with_at():
    old_feature = weekly.is_feature_enabled
    old_deputy = weekly.is_deputy_or_above
    try:
        weekly.is_feature_enabled = lambda group_id, feature: True
        weekly.is_deputy_or_above = lambda user_id: True
        for text, subgroup in [('A团进度', 'HHC-A'), ('总部进度', 'HHC'), ('帮我添加V团进度', 'HHC-V')]:
            reply = weekly.try_handle(text, _ctx(text, mention=True))
            assert reply == f'请同时发送 {subgroup} 进度截图喵。'
            routed = non_at_group_commands.route(text, _ctx(text, mention=True))
            assert routed and routed.get('handled') is True
            assert routed.get('non_at_handler') == 'weekly_control'
            assert routed.get('reply') == f'请同时发送 {subgroup} 进度截图喵。'
    finally:
        weekly.is_feature_enabled = old_feature
        weekly.is_deputy_or_above = old_deputy




def test_headquarters_same_message_image_routes_weekly_upload():
    old_feature = weekly.is_feature_enabled
    old_deputy = weekly.is_deputy_or_above
    old_processed = weekly._is_processed_message
    old_mark = weekly._mark_processed_message
    old_store = weekly._store_item
    try:
        weekly.is_feature_enabled = lambda group_id, feature: True
        weekly.is_deputy_or_above = lambda user_id: True
        weekly._is_processed_message = lambda message_id: False
        weekly._mark_processed_message = lambda message_id, group_id: None
        def fake_store(ctx):
            assert ctx['content'] == 'HHC进度'
            assert weekly.weekly_trigger_check(ctx)['keyword_ok'] is True
            return {
                'submission_id': weekly._submission_id(ctx),
                'subgroup': 'HHC',
                'download_status': 'downloaded',
                'image_validation': {'is_valid': True, 'detected_progress': '10/10'},
            }
        weekly._store_item = fake_store
        assert weekly.try_handle('总部进度', _ctx('总部进度', image=True)) is None
        routed = non_at_group_commands.route('总部进度', _ctx('总部进度', image=True, mention=True))
        assert routed and routed.get('handled') is True
        assert routed.get('non_at_handler') == 'weekly_control'
        assert routed.get('reply') == '收到 HHC 本周汇报截图喵，进度 10/10。'
    finally:
        weekly.is_feature_enabled = old_feature
        weekly.is_deputy_or_above = old_deputy
        weekly._is_processed_message = old_processed
        weekly._mark_processed_message = old_mark
        weekly._store_item = old_store

def test_text_then_image_uses_pending_subgroup_intent():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_pending = weekly.PENDING_UPLOAD_INTENTS_PATH
        old_feature = weekly.is_feature_enabled
        old_deputy = weekly.is_deputy_or_above
        old_processed = weekly._is_processed_message
        old_mark = weekly._mark_processed_message
        old_store = weekly._store_item
        try:
            weekly.STATE_BASE = Path(td)
            weekly.PENDING_UPLOAD_INTENTS_PATH = Path(td) / 'pending_upload_intents.json'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_deputy_or_above = lambda user_id: True
            weekly._is_processed_message = lambda message_id: False
            weekly._mark_processed_message = lambda message_id, group_id: None
            def fake_store(ctx):
                assert ctx['content'] == 'HHC-V进度'
                return {
                    'submission_id': weekly._submission_id(ctx),
                    'subgroup': 'HHC-V',
                    'download_status': 'downloaded',
                    'image_validation': {'is_valid': True, 'detected_progress': '10/10'},
                }
            weekly._store_item = fake_store
            prompt = non_at_group_commands.route('V团进度', _ctx('V团进度', mention=True))
            assert prompt and prompt.get('reply') == '请同时发送 HHC-V 进度截图喵。'
            assert weekly.has_pending_weekly_upload_intent(_ctx('V团进度', mention=True))
            assert non_at_group_commands.route('', _ctx('', image=True)) is None
            routed = non_at_group_commands.route('', _ctx('', image=True, mention=True))
            assert routed and routed.get('handled') is True
            assert routed.get('non_at_handler') == 'weekly_control'
            assert routed.get('reply') == '收到 HHC-V 本周汇报截图喵，进度 10/10。'
            assert not weekly.has_pending_weekly_upload_intent(_ctx('V团进度', mention=True))
        finally:
            weekly.STATE_BASE = old_state
            weekly.PENDING_UPLOAD_INTENTS_PATH = old_pending
            weekly.is_feature_enabled = old_feature
            weekly.is_deputy_or_above = old_deputy
            weekly._is_processed_message = old_processed
            weekly._mark_processed_message = old_mark
            weekly._store_item = old_store


def test_image_then_text_uses_pending_upload_image():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_pending_intents = weekly.PENDING_UPLOAD_INTENTS_PATH
        old_pending_images = weekly.PENDING_UPLOAD_IMAGES_PATH
        old_feature = weekly.is_feature_enabled
        old_deputy = weekly.is_deputy_or_above
        old_processed = weekly._is_processed_message
        old_mark = weekly._mark_processed_message
        old_store = weekly._store_item
        try:
            weekly.STATE_BASE = Path(td)
            weekly.PENDING_UPLOAD_INTENTS_PATH = Path(td) / 'pending_upload_intents.json'
            weekly.PENDING_UPLOAD_IMAGES_PATH = Path(td) / 'pending_upload_images.json'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_deputy_or_above = lambda user_id: True
            weekly._is_processed_message = lambda message_id: False
            weekly._mark_processed_message = lambda message_id, group_id: None

            def fake_store(ctx):
                assert ctx['content'] == 'HHC-A进度'
                assert ctx['message_id'] == 'msg-image'
                assert ctx['trigger_message_id'] == 'msg-A团'
                assert weekly._extract_images(ctx.get('media'), ctx.get('message_segments'))
                return {
                    'submission_id': weekly._submission_id(ctx),
                    'subgroup': 'HHC-A',
                    'download_status': 'downloaded',
                    'image_validation': {'is_valid': True, 'detected_progress': '8/10'},
                }

            weekly._store_item = fake_store
            image_ctx = {**_ctx('', image=True), 'message_id': 'msg-image'}
            image_result = non_at_group_commands.route('', image_ctx)
            assert image_result and image_result.get('handled') is True
            assert image_result.get('reply') in {None, ''}
            assert weekly.has_pending_weekly_upload_image(_ctx('A团'))

            routed = non_at_group_commands.route('A团', {**_ctx('A团'), 'message_id': 'msg-A团'})
            assert routed and routed.get('handled') is True
            assert routed.get('non_at_handler') == 'weekly_control'
            assert routed.get('reply') == '收到 HHC-A 本周汇报截图喵，进度 8/10。'
            assert not weekly.has_pending_weekly_upload_image(_ctx('A团'))
        finally:
            weekly.STATE_BASE = old_state
            weekly.PENDING_UPLOAD_INTENTS_PATH = old_pending_intents
            weekly.PENDING_UPLOAD_IMAGES_PATH = old_pending_images
            weekly.is_feature_enabled = old_feature
            weekly.is_deputy_or_above = old_deputy
            weekly._is_processed_message = old_processed
            weekly._mark_processed_message = old_mark
            weekly._store_item = old_store


def test_image_then_this_is_subgroup_progress_uses_pending_upload_image():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_pending_intents = weekly.PENDING_UPLOAD_INTENTS_PATH
        old_pending_images = weekly.PENDING_UPLOAD_IMAGES_PATH
        old_feature = weekly.is_feature_enabled
        old_deputy = weekly.is_deputy_or_above
        old_processed = weekly._is_processed_message
        old_mark = weekly._mark_processed_message
        old_store = weekly._store_item
        try:
            weekly.STATE_BASE = Path(td)
            weekly.PENDING_UPLOAD_INTENTS_PATH = Path(td) / 'pending_upload_intents.json'
            weekly.PENDING_UPLOAD_IMAGES_PATH = Path(td) / 'pending_upload_images.json'
            weekly.is_feature_enabled = lambda group_id, feature: True
            weekly.is_deputy_or_above = lambda user_id: True
            weekly._is_processed_message = lambda message_id: False
            weekly._mark_processed_message = lambda message_id, group_id: None

            def fake_store(ctx):
                assert ctx['content'] == 'HHC-V进度'
                assert ctx['message_id'] == 'msg-image'
                assert ctx['trigger_message_id'] == 'msg-this-is-v'
                assert weekly._extract_images(ctx.get('media'), ctx.get('message_segments'))
                return {
                    'submission_id': weekly._submission_id(ctx),
                    'subgroup': 'HHC-V',
                    'download_status': 'downloaded',
                    'image_validation': {'is_valid': True, 'detected_progress': '10/10'},
                }

            weekly._store_item = fake_store
            image_ctx = {**_ctx('', image=True), 'message_id': 'msg-image'}
            image_result = non_at_group_commands.route('', image_ctx)
            assert image_result and image_result.get('handled') is True

            text = '这就是V团进度'
            assert weekly.is_direct_weekly_subgroup_upload_command(text, text, [])
            routed = non_at_group_commands.route(text, {**_ctx(text), 'message_id': 'msg-this-is-v'})
            assert routed and routed.get('handled') is True
            assert routed.get('non_at_handler') == 'weekly_control'
            assert routed.get('reply') == '收到 HHC-V 本周汇报截图喵，进度 10/10。'
            assert not weekly.has_pending_weekly_upload_image(_ctx(text))
        finally:
            weekly.STATE_BASE = old_state
            weekly.PENDING_UPLOAD_INTENTS_PATH = old_pending_intents
            weekly.PENDING_UPLOAD_IMAGES_PATH = old_pending_images
            weekly.is_feature_enabled = old_feature
            weekly.is_deputy_or_above = old_deputy
            weekly._is_processed_message = old_processed
            weekly._mark_processed_message = old_mark
            weekly._store_item = old_store


def test_plain_subgroup_text_without_pending_image_stays_silent():
    with tempfile.TemporaryDirectory() as td:
        old_state = weekly.STATE_BASE
        old_pending_images = weekly.PENDING_UPLOAD_IMAGES_PATH
        old_feature = weekly.is_feature_enabled
        try:
            weekly.STATE_BASE = Path(td)
            weekly.PENDING_UPLOAD_IMAGES_PATH = Path(td) / 'pending_upload_images.json'
            weekly.is_feature_enabled = lambda group_id, feature: True
            routed = non_at_group_commands.route('A团', _ctx('A团'))
            assert routed is None
            assert not weekly.has_pending_weekly_upload_image(_ctx('A团'))
        finally:
            weekly.STATE_BASE = old_state
            weekly.PENDING_UPLOAD_IMAGES_PATH = old_pending_images
            weekly.is_feature_enabled = old_feature


def test_pending_qqma_parse_replies_without_generic_qqma_fallthrough():
    old_feature = weekly.is_feature_enabled
    old_deputy = weekly.is_deputy_or_above
    old_processed = weekly._is_processed_message
    old_mark = weekly._mark_processed_message
    old_store = weekly._store_item
    try:
        weekly.is_feature_enabled = lambda group_id, feature: True
        weekly.is_deputy_or_above = lambda user_id: True
        weekly._is_processed_message = lambda message_id: False
        weekly._mark_processed_message = lambda message_id, group_id: None

        def fake_store(ctx):
            return {
                'submission_id': weekly._submission_id(ctx),
                'subgroup': 'HHC-V',
                'download_status': 'downloaded',
                'image_validation': {
                    'is_valid': False,
                    'image_validation_status': 'qqma_parse_failed',
                    'reason': 'not_weekly_task_screenshot:unknown',
                },
            }

        weekly._store_item = fake_store

        routed = non_at_group_commands.route('V团进度', _ctx('V团进度', image=True, mention=True))
        assert routed and routed.get('handled') is True
        assert routed.get('non_at_handler') == 'weekly_control'
        assert '收到 HHC-V 本周汇报截图' in routed.get('reply', '')
        assert '待复验' in routed.get('reply', '')
    finally:
        weekly.is_feature_enabled = old_feature
        weekly.is_deputy_or_above = old_deputy
        weekly._is_processed_message = old_processed
        weekly._mark_processed_message = old_mark
        weekly._store_item = old_store


def test_delete_weekly_subgroup_record_does_not_prompt_for_upload():
    with tempfile.TemporaryDirectory() as td:
        old_feature = weekly.is_feature_enabled
        old_state = weekly.STATE_BASE
        old_pending = weekly.PENDING_UPLOAD_INTENTS_PATH
        try:
            weekly.STATE_BASE = Path(td)
            weekly.PENDING_UPLOAD_INTENTS_PATH = Path(td) / 'pending_upload_intents.json'
            weekly.is_feature_enabled = lambda group_id, feature: True
            text = '删除本周M团汇报截图和记录'
            assert not weekly.is_direct_weekly_subgroup_upload_command(f'@Alyx {text}', text, [{'type': 'at', 'data': {'qq': '2267236706'}}])
            routed = non_at_group_commands.route(text, {
                **_ctx(text),
                'raw_text': f'@Alyx {text}',
                'has_bot_mention': True,
                'message_segments': [{'type': 'at', 'data': {'qq': '2267236706'}}],
            })
            assert not (routed and routed.get('non_at_handler') == 'weekly_control')
            assert not weekly.has_pending_weekly_upload_intent(_ctx(text))
        finally:
            weekly.STATE_BASE = old_state
            weekly.PENDING_UPLOAD_INTENTS_PATH = old_pending
            weekly.is_feature_enabled = old_feature


def test_embedded_example_upload_phrase_does_not_trigger_weekly_upload():
    with tempfile.TemporaryDirectory() as td:
        old_feature = weekly.is_feature_enabled
        old_state = weekly.STATE_BASE
        old_pending = weekly.PENDING_UPLOAD_INTENTS_PATH
        try:
            weekly.STATE_BASE = Path(td)
            weekly.PENDING_UPLOAD_INTENTS_PATH = Path(td) / 'pending_upload_intents.json'
            weekly.is_feature_enabled = lambda group_id, feature: True
            text = '现在布置一个任务，以后只要是指令但被姐姐漏掉转发到你这里的会话，你一定要识别会话意图然后自己调用脚本手动执行这个指令，帮你姐姐兜底。比如说“我要上传V团进度”但这个指令没有被你姐识别到转发给你，那你就要手动调用这个上传截图的脚本，把进度记录下来。知道了吗'
            assert not weekly.is_direct_weekly_subgroup_upload_command(text, text, [])
            assert weekly.try_handle(text, {**_ctx(text), 'scene': 'private', 'group_id': '', 'has_bot_mention': True}) is None
            assert not weekly.has_pending_weekly_upload_intent({**_ctx(text), 'group_id': '', 'scene': 'private'})
        finally:
            weekly.STATE_BASE = old_state
            weekly.PENDING_UPLOAD_INTENTS_PATH = old_pending
            weekly.is_feature_enabled = old_feature

def test_plain_progress_chat_does_not_trigger_weekly_upload():
    old_feature = weekly.is_feature_enabled
    try:
        weekly.is_feature_enabled = lambda group_id, feature: True
        text = '今天进度怎么样'
        assert not weekly.is_direct_weekly_subgroup_upload_command(text, text, [])
        assert weekly.try_handle(text, _ctx(text)) is None
        routed = non_at_group_commands.route(text, _ctx(text))
        assert not (routed and routed.get('non_at_handler') == 'weekly_control')
    finally:
        weekly.is_feature_enabled = old_feature


if __name__ == '__main__':
    test_direct_subgroup_progress_requires_explicit_at()
    test_direct_subgroup_progress_prompts_for_image_with_at()
    test_headquarters_same_message_image_routes_weekly_upload()
    test_text_then_image_uses_pending_subgroup_intent()
    test_image_then_text_uses_pending_upload_image()
    test_image_then_this_is_subgroup_progress_uses_pending_upload_image()
    test_plain_subgroup_text_without_pending_image_stays_silent()
    test_pending_qqma_parse_replies_without_generic_qqma_fallthrough()
    test_delete_weekly_subgroup_record_does_not_prompt_for_upload()
    test_embedded_example_upload_phrase_does_not_trigger_weekly_upload()
    test_plain_progress_chat_does_not_trigger_weekly_upload()
    print('ok')
