from __future__ import annotations

import json
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from plugins.arsenal import launch_notice_gate as gate


def test_delivery_mirror_maps_windows_host_path_to_runtime_mount(monkeypatch, tmp_path):
    monkeypatch.setenv('ALYX_ARTIFACT_ROOT_HOST', r'D:\AIRInstances\alyx\artifacts')
    monkeypatch.setenv('ALYX_ARTIFACT_ROOT', str(tmp_path))
    target = tmp_path / 'run' / 'launch_notice_delivery.json'
    target.parent.mkdir()
    gate._sync_delivery({'run_id': 'run', 'status': 'pending',
                         'delivery_path': r'D:\AIRInstances\alyx\artifacts\run\launch_notice_delivery.json'})
    assert json.loads(target.read_text(encoding='utf-8'))['status'] == 'pending'


@contextmanager
def _sandbox(send):
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with (
            patch.object(gate, 'PENDING_PATH', root / 'pending.json'),
            patch.object(gate, 'LOCK_PATH', root / 'gate.lock'),
            patch.object(gate, 'send_group_reply', side_effect=send),
            patch.object(gate, '_native_desktop_process', return_value=False),
            patch.object(gate, 'resolve_group_reply_delivery_absent', return_value={
                'success': True, 'retry_allowed': True, 'released': True, 'previous_status': 'delivery_unknown',
            }),
        ):
            yield root


def _paths(root: Path, run_id: str) -> dict[str, Path]:
    return {'launch_notice': root / f'{run_id}.txt', 'launch_notice_delivery': root / f'{run_id}.delivery.json'}


def _reply(preview_id: str, text: str, *, user_id: str = gate.APPROVER_USER_ID, group_id: str = gate.PREVIEW_GROUP_ID, extra: list[dict] | None = None) -> dict:
    return {
        'message_type': 'group', 'group_id': group_id, 'user_id': user_id, 'message_id': 'in-' + text,
        'message': [{'type': 'reply', 'data': {'id': preview_id}}, *(extra or []), {'type': 'text', 'data': {'text': text}}],
    }


def test_windows_preview_is_handed_to_air_timer_without_native_send() -> None:
    calls = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True, 'message_id': 'preview-id'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        with patch.object(gate, '_native_desktop_process', return_value=True):
            result = gate.prepare_preview(paths=_paths(root, 'queued'), run_id='queued', notice='N', added_skus=['sku'])
        assert result['status'] == 'preview_queued' and calls == []
        gate.sweep_due_gates(now_epoch=100)
        state = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['queued']
        assert calls == [gate.PREVIEW_GROUP_ID]
        assert state['status'] == 'pending' and state['auto_dispatch_at_epoch'] == 1900


def test_explicit_preview_resend_replaces_one_pending_gate() -> None:
    calls = []
    def send(group_id, *_args, **kwargs):
        calls.append((group_id, kwargs.get('source')))
        return {'success': True, 'message_id': f'id-{len(calls)}'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        gate.prepare_preview(paths=_paths(root, 'one'), run_id='one', notice='N', added_skus=['sku'])
        assert gate.queue_preview_resend('one')['status'] == 'preview_queued'
        gate.sweep_due_gates(now_epoch=100)
        state = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['one']
        assert state['preview_message_id'] == 'id-2'
        assert state['superseded_preview_message_id'] == 'id-1'
        assert state['status'] == 'pending' and state['auto_dispatch_at_epoch'] == 1900
        assert calls[-1][1] == 'ironblood_arsenal_launch_notice_preview_resend'


def test_preview_resend_requires_receipt_or_official_absence_proof() -> None:
    with _sandbox(lambda *_a, **_k: {'success': True, 'message_id': 'one'}) as root:
        gate.prepare_preview(paths=_paths(root, 'one'), run_id='one', notice='N', added_skus=['sku'])
        with gate._locked():
            store = gate._load_store(); state = store['gates']['one']
            state['status'] = 'failed'; state['preview_delivery']['status'] = 'unknown'
            gate._save_gate(store, state)
        assert not gate.queue_preview_resend('one')['ok']
        with gate._locked():
            store = gate._load_store(); state = store['gates']['one']
            state['preview_delivery']['status'] = 'failed'
            state['preview_absence_proof'] = 'official_group_history_complete_after_receipt_window_no_exact_match'
            gate._save_gate(store, state)
        assert gate.queue_preview_resend('one')['status'] == 'preview_queued'


def test_runs_are_independent_and_duplicate_prepare_does_not_repeat_preview() -> None:
    calls: list[str] = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True, 'message_id': f'm-{len(calls)}'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        first = gate.prepare_preview(paths=_paths(root, 'one'), run_id='one', notice='N1', added_skus=['a'])
        second = gate.prepare_preview(paths=_paths(root, 'two'), run_id='two', notice='N2', added_skus=['b'])
        repeated = gate.prepare_preview(paths=_paths(root, 'one'), run_id='one', notice='N1', added_skus=['a'])
        assert first['pending_approval'] and second['pending_approval']
        assert repeated['reason'] == 'already_prepared'
        assert repeated['status'] == 'pending'
        assert calls == [gate.PREVIEW_GROUP_ID, gate.PREVIEW_GROUP_ID]
        store = json.loads((root / 'pending.json').read_text(encoding='utf-8'))
        assert set(store['gates']) == {'one', 'two'}
        mirror = json.loads(_paths(root, 'one')['launch_notice_delivery'].read_text(encoding='utf-8'))
        assert mirror['status'] == 'pending'
        assert mirror['pending_approval'] is True


def test_legacy_singleton_migrates_manual_only_and_does_not_block_new_preview() -> None:
    calls: list[str] = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True, 'message_id': 'new-preview'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=10000):
        (root / 'pending.json').write_text(json.dumps({'run_id': 'legacy', 'status': 'pending', 'preview_message_id': 'old'}), encoding='utf-8')
        result = gate.prepare_preview(paths=_paths(root, 'new'), run_id='new', notice='N', added_skus=['sku'])
        assert result['pending_approval']
        assert gate.sweep_due_gates(now_epoch=999999)['dispatched_run_ids'] == ['new']
        store = json.loads((root / 'pending.json').read_text(encoding='utf-8'))
        assert store['gates']['legacy']['legacy_manual_only'] is True
        assert store['gates']['legacy']['auto_dispatch_enabled'] is False
        assert set(store['gates']) == {'legacy', 'new'}


def test_successful_preview_with_message_id_dispatches_at_30_minutes_only() -> None:
    calls: list[str] = []
    preview_text: list[str] = []
    def send(group_id, text, *_args, **_kwargs):
        calls.append(group_id)
        if group_id == gate.PREVIEW_GROUP_ID:
            preview_text.append(text)
        return {'success': True, 'message_id': f'id-{group_id}-{len(calls)}'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        preview = gate.prepare_preview(paths=_paths(root, 'due'), run_id='due', notice='N', added_skus=['sku'])
        assert preview['pending_approval'] and '30分钟' in preview_text[0]
        assert gate.sweep_due_gates(now_epoch=1899)['dispatched_run_ids'] == []
        assert gate.sweep_due_gates(now_epoch=1900)['dispatched_run_ids'] == ['due']
        assert calls == [gate.PREVIEW_GROUP_ID, *gate.REMAINING_GROUP_IDS]
        assert gate.sweep_due_gates(now_epoch=1901)['dispatched_run_ids'] == []


def test_preview_without_message_id_never_auto_dispatches() -> None:
    calls: list[str] = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        preview = gate.prepare_preview(paths=_paths(root, 'unknown'), run_id='unknown', notice='N', added_skus=['sku'])
        assert preview['status'] == 'failed'
        assert preview['preview_delivery']['status'] == 'unknown'
        assert gate.prepare_preview(paths=_paths(root, 'unknown'), run_id='unknown', notice='N', added_skus=['sku'])['reason'] == 'already_prepared'
        assert gate.sweep_due_gates(now_epoch=99999)['dispatched_run_ids'] == []
        assert calls == [gate.PREVIEW_GROUP_ID]


def test_preview_failure_cannot_resume_target_delivery_and_bad_store_is_preserved() -> None:
    def failed_preview(*_args, **_kwargs):
        return {'success': False, 'reason': 'offline'}
    with _sandbox(failed_preview) as root:
        gate.prepare_preview(paths=_paths(root, 'preview-failed'), run_id='preview-failed', notice='N', added_skus=['sku'])
        assert gate.resume_dispatch('preview-failed')['reason'] == 'preview_not_confirmed'

    with _sandbox(failed_preview) as root:
        pending = root / 'pending.json'
        pending.write_text('{bad json', encoding='utf-8')
        result = gate.prepare_preview(paths=_paths(root, 'blocked'), run_id='blocked', notice='N', added_skus=['sku'])
        assert result['reason'] == 'gate_storage_invalid'
        assert pending.read_text(encoding='utf-8') == '{bad json'


def test_master_reply_pauses_then_can_explicitly_confirm_or_cancel() -> None:
    calls: list[str] = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True, 'message_id': f'id-{len(calls)}'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        first = gate.prepare_preview(paths=_paths(root, 'pause'), run_id='pause', notice='N', added_skus=['sku'])
        paused = gate.handle_message(_reply(first['preview_message_id'], '先等等', extra=[{'type': 'at', 'data': {'qq': '1'}}]))
        assert paused['status'] == 'paused'
        assert gate.sweep_due_gates(now_epoch=99999)['dispatched_run_ids'] == []
        confirmed = gate.handle_message(_reply(first['preview_message_id'], gate.APPROVAL_TEXT))
        assert confirmed['status'] == 'sent'
        second = gate.prepare_preview(paths=_paths(root, 'cancel'), run_id='cancel', notice='N', added_skus=['sku'])
        cancelled = gate.handle_message(_reply(second['preview_message_id'], gate.CANCEL_TEXT))
        assert cancelled['status'] == 'cancelled'
        assert gate.sweep_due_gates(now_epoch=99999)['dispatched_run_ids'] == []


def test_other_people_or_groups_do_not_pause_a_preview() -> None:
    def send(group_id, *_args, **_kwargs):
        return {'success': True, 'message_id': 'preview-id' if group_id == gate.PREVIEW_GROUP_ID else f'target-{group_id}'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        preview = gate.prepare_preview(paths=_paths(root, 'only-master'), run_id='only-master', notice='N', added_skus=['sku'])
        assert not gate.handle_message(_reply(preview['preview_message_id'], '任意文字', user_id='other'))['handled']
        assert not gate.handle_message(_reply(preview['preview_message_id'], '任意文字', group_id='other'))['handled']
        assert gate.sweep_due_gates(now_epoch=1900)['dispatched_run_ids'] == ['only-master']


def test_partial_failure_retries_only_failed_and_unknown_requires_manual_resolution() -> None:
    attempts: dict[str, int] = {}
    fail_gid = gate.REMAINING_GROUP_IDS[1]
    def send(group_id, *_args, **_kwargs):
        attempts[group_id] = attempts.get(group_id, 0) + 1
        if group_id == fail_gid and attempts[group_id] == 1:
            return {'success': False, 'reason': 'temporary'}
        return {'success': True, 'message_id': f'{group_id}-{attempts[group_id]}'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        preview = gate.prepare_preview(paths=_paths(root, 'partial'), run_id='partial', notice='N', added_skus=['sku'])
        assert gate.handle_message(_reply(preview['preview_message_id'], gate.APPROVAL_TEXT))['status'] == 'failed'
        assert gate.resume_dispatch('partial')['status'] == 'sent'
        assert attempts[fail_gid] == 2
        assert all(attempts[group] == 1 for group in gate.REMAINING_GROUP_IDS if group != fail_gid)

    def unknown_send(group_id, *_args, **_kwargs):
        return {'success': True, 'message_id': 'preview'} if group_id == gate.PREVIEW_GROUP_ID else {'success': True}
    with _sandbox(unknown_send) as root, patch.object(gate, '_epoch', return_value=100):
        preview = gate.prepare_preview(paths=_paths(root, 'uncertain'), run_id='uncertain', notice='N', added_skus=['sku'])
        assert gate.handle_message(_reply(preview['preview_message_id'], gate.APPROVAL_TEXT))['status'] == 'failed'
        assert gate.resume_dispatch('uncertain')['reason'] == 'manual_resolution_required'


def test_startup_sweep_recovers_due_persisted_run_once() -> None:
    calls: list[str] = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True, 'message_id': f'id-{len(calls)}'}
    with _sandbox(send) as root, patch.object(gate, '_epoch', return_value=100):
        gate.prepare_preview(paths=_paths(root, 'restart'), run_id='restart', notice='N', added_skus=['sku'])
        # This uses only persisted state: a fresh process would call this from its timer.
        assert gate.sweep_due_gates(now_epoch=1900)['dispatched_run_ids'] == ['restart']
        assert gate.sweep_due_gates(now_epoch=1900)['dispatched_run_ids'] == []


def test_interrupted_target_claim_becomes_manual_unknown_not_a_resend() -> None:
    calls: list[str] = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True, 'message_id': f'id-{group_id}'}
    with _sandbox(send) as root:
        state = {
            'run_id': 'interrupted', 'status': 'dispatching', 'notice_content': 'N',
            'preview_message_id': 'preview', 'preview_delivery': {'status': 'sent'}, 'approved_at': 'earlier',
            'target_group_ids': [gate.REMAINING_GROUP_IDS[0]], 'remaining_deliveries': {
                gate.REMAINING_GROUP_IDS[0]: {'group_id': gate.REMAINING_GROUP_IDS[0], 'status': 'sending'},
            }, 'unknown_group_ids': [], 'failed_group_ids': [],
        }
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'interrupted': state}}), encoding='utf-8')
        assert gate.resume_dispatch('interrupted')['reason'] == 'manual_resolution_required'
        assert calls == []
        store = json.loads((root / 'pending.json').read_text(encoding='utf-8'))
        assert store['gates']['interrupted']['remaining_deliveries'][gate.REMAINING_GROUP_IDS[0]]['status'] == 'unknown'


def test_sweep_requires_confirmed_preview_and_positive_deadline() -> None:
    calls: list[str] = []
    def send(group_id, *_args, **_kwargs):
        calls.append(group_id)
        return {'success': True, 'message_id': 'never-used'}
    with _sandbox(send) as root:
        state = {
            'run_id': 'bad-due', 'status': 'pending', 'auto_dispatch_enabled': True,
            'preview_message_id': 'preview', 'preview_delivery': {'status': 'sent'}, 'auto_dispatch_at_epoch': 0,
            'remaining_deliveries': {}, 'target_group_ids': list(gate.REMAINING_GROUP_IDS),
        }
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'bad-due': state}}), encoding='utf-8')
        assert gate.sweep_due_gates(now_epoch=99999)['dispatched_run_ids'] == []
        assert calls == []


class _ReceiptClient:
    def __init__(self, messages: list[dict]):
        self.messages = messages

    def call_api(self, action, _payload, **_kwargs):
        assert action == 'get_group_msg_history'
        return {'ok': True, 'body': {'data': {'messages': self.messages}}}

    def get_msg(self, message_id):
        matched = next((row for row in self.messages if str(row.get('message_id')) == str(message_id)), None)
        return {'ok': bool(matched), 'body': {'data': matched or {}}}


def _unknown_preview_state(notice: str = 'NOTICE\nMEDIA:/one.png\nMEDIA:/two.png') -> tuple[dict, str, int]:
    preview_text, images, _audio = gate._split_media_directives(gate._preview_message(notice))
    return ({
        'run_id': 'receipt-run', 'status': 'failed', 'notice_content': notice, 'preview_message_id': '',
        'preview_receipt_text': preview_text, 'preview_expected_image_count': len(images),
        'preview_request_started_at_epoch': 1000, 'preview_request_finished_at_epoch': 1120,
        'preview_delivery': {'status': 'unknown', 'result': {'outbound_elapsed_ms': 120000}},
        'auto_dispatch_enabled': False, 'auto_dispatch_at_epoch': 0, 'remaining_deliveries': {},
        'failed_group_ids': [], 'unknown_group_ids': [gate.PREVIEW_GROUP_ID], 'target_group_ids': [],
    }, preview_text, len(images))


def _receipt(message_id: str, text: str, image_count: int, *, when: int = 1130, group_id: str = gate.PREVIEW_GROUP_ID, sender: str = 'bot') -> dict:
    return {
        'message_id': message_id, 'message_type': 'group', 'group_id': group_id,
        'sender': {'user_id': sender}, 'time': when,
        'raw_message': text + ''.join(f'[CQ:image,file={index}]' for index in range(image_count)),
        'message': [{'type': 'text', 'data': {'text': text}}, *[{'type': 'image', 'data': {'file': str(index)}} for index in range(image_count)]],
    }


def test_unknown_preview_reconciles_real_receipt_without_resend_and_uses_receipt_deadline() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('receipt recovery must never send')
    with _sandbox(no_send) as root:
        state, text, images = _unknown_preview_state()
        state['delivery_path'] = str(root / 'receipt.delivery.json')
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        client = _ReceiptClient([_receipt('123', text, images)])
        with patch.object(gate, 'get_snowluma_client', return_value=client), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            result = gate.sweep_due_gates(now_epoch=2000)
        assert result['reconciled_preview_run_ids'] == ['receipt-run']
        stored = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']
        assert stored['status'] == 'pending'
        assert stored['preview_message_id'] == '123'
        assert stored['auto_dispatch_at_epoch'] == 1130 + gate.AUTO_DISPATCH_SECONDS
        artifact = json.loads((root / 'receipt.delivery.json').read_text(encoding='utf-8'))
        assert artifact['pending_approval'] is True and artifact['preview_message_id'] == '123'
        assert artifact['auto_dispatch_at_epoch'] == 1130 + gate.AUTO_DISPATCH_SECONDS


def test_unknown_preview_rejects_unverified_or_ambiguous_receipts() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('exhausted recovery budget must not send')
    invalids = [
        lambda text, images: [_receipt('1', text, images, when=900)],
        lambda text, images: [_receipt('1', text, images, group_id='wrong')],
        lambda text, images: [_receipt('1', text, images, sender='other')],
        lambda text, images: [_receipt('1', text + ' altered', images)],
        lambda text, images: [_receipt('1', text, images + 1)],
    ]
    for rows_for in invalids:
        with _sandbox(no_send) as root:
            state, text, images = _unknown_preview_state()
            state['preview_attempt_count'] = gate.MAX_AUTOMATIC_PREVIEW_ATTEMPTS
            (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
            with patch.object(gate, 'get_snowluma_client', return_value=_ReceiptClient(rows_for(text, images))), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
                result = gate.sweep_due_gates(now_epoch=2000)
                assert result['reconciled_preview_run_ids'] == []
                assert result['failed_absent_preview_run_ids'] == ['receipt-run']
            stored = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']
            assert stored['status'] == 'failed'

    with _sandbox(no_send) as root:
        state, text, images = _unknown_preview_state()
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        client = _ReceiptClient([_receipt('1', text, images), _receipt('2', text, images)])
        with patch.object(gate, 'get_snowluma_client', return_value=client), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            result = gate.sweep_due_gates(now_epoch=2000)
        assert result['reconciled_preview_run_ids'] == []
        assert result['retried_preview_run_ids'] == []
        stored = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']
        assert stored['preview_delivery']['status'] == 'unknown'


def test_master_reply_to_unknown_receipt_reconciles_before_confirming() -> None:
    sent: list[str] = []
    def send(group_id, *_args, **_kwargs):
        sent.append(group_id)
        return {'success': True, 'message_id': f'target-{group_id}'}
    with _sandbox(send) as root:
        state, text, images = _unknown_preview_state('NOTICE')
        state['target_group_ids'] = [gate.REMAINING_GROUP_IDS[0]]
        state['remaining_deliveries'] = {gate.REMAINING_GROUP_IDS[0]: {'group_id': gate.REMAINING_GROUP_IDS[0], 'status': 'pending'}}
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        client = _ReceiptClient([_receipt('321', text, images)])
        with patch.object(gate, 'get_snowluma_client', return_value=client), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            result = gate.handle_message(_reply('321', gate.APPROVAL_TEXT))
        assert result['status'] == 'sent'
        assert sent == [gate.REMAINING_GROUP_IDS[0]]


def test_historical_master_reply_after_unknown_receipt_stops_auto_dispatch() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('historical reply recovery must not send')
    def history_reply(text: str, *, when: int = 1140) -> dict:
        return {
            'message_id': 'reply-1', 'message_type': 'group', 'group_id': gate.PREVIEW_GROUP_ID,
            'sender': {'user_id': gate.APPROVER_USER_ID}, 'time': when,
            'message': [{'type': 'reply', 'data': {'id': '123'}}, {'type': 'text', 'data': {'text': text}}],
        }
    cases = [(gate.CANCEL_TEXT, 'cancelled'), ('先暂停', 'paused')]
    for reply_text, expected_status in cases:
        with _sandbox(no_send) as root:
            state, text, images = _unknown_preview_state('NOTICE')
            (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
            client = _ReceiptClient([_receipt('123', text, images), history_reply(reply_text)])
            with patch.object(gate, 'get_snowluma_client', return_value=client), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
                result = gate.sweep_due_gates(now_epoch=99999)
            assert result['dispatched_run_ids'] == []
            stored = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']
            assert stored['status'] == expected_status
            assert stored['auto_dispatch_enabled'] is False


def test_historical_master_confirmation_authorizes_existing_dispatcher_once() -> None:
    sent: list[str] = []
    def send(group_id, *_args, **_kwargs):
        sent.append(group_id)
        return {'success': True, 'message_id': f'target-{group_id}'}
    with _sandbox(send) as root:
        state, text, images = _unknown_preview_state('NOTICE')
        target = gate.REMAINING_GROUP_IDS[0]
        state['target_group_ids'] = [target]
        state['remaining_deliveries'] = {target: {'group_id': target, 'status': 'pending'}}
        confirmed = {
            'message_id': 'history-confirm', 'message_type': 'group', 'group_id': gate.PREVIEW_GROUP_ID,
            'sender': {'user_id': gate.APPROVER_USER_ID}, 'time': 1140,
            'message': [{'type': 'reply', 'data': {'id': '123'}}, {'type': 'text', 'data': {'text': gate.APPROVAL_TEXT}}],
        }
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        client = _ReceiptClient([_receipt('123', text, images), confirmed])
        with patch.object(gate, 'get_snowluma_client', return_value=client), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            result = gate.sweep_due_gates(now_epoch=99999)
            repeated = gate.sweep_due_gates(now_epoch=99999)
        assert result['dispatched_run_ids'] == ['receipt-run']
        assert repeated['dispatched_run_ids'] == []
        assert sent == [target]


def test_sent_gate_updates_only_its_delivery_mirror() -> None:
    sent: list[str] = []
    def send(group_id, *_args, **_kwargs):
        sent.append(group_id)
        return {'success': True, 'message_id': f'target-{group_id}'}
    with _sandbox(send) as root:
        state, text, images = _unknown_preview_state('NOTICE')
        target = gate.REMAINING_GROUP_IDS[0]
        state.update({'status': 'approved', 'approved_at': gate._now(),
                      'preview_message_id': '123',
                      'preview_delivery': {'status': 'sent', 'message_id': '123'},
                      'target_group_ids': [target],
                      'remaining_deliveries': {target: {'group_id': target, 'status': 'pending'}}})
        state['delivery_path'] = str(root / 'delivery.json')
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        result = gate.sweep_due_gates(now_epoch=99999)
        assert result['dispatched_run_ids'] == ['receipt-run']
        assert sent == [target]
        delivery = json.loads(Path(state['delivery_path']).read_text(encoding='utf-8'))
        assert delivery['status'] == 'sent'
        assert delivery['sent'] is True


def test_later_historical_pause_overrides_earlier_confirmation() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('later pause must suppress historical confirmation dispatch')
    with _sandbox(no_send) as root:
        state, text, images = _unknown_preview_state('NOTICE')
        confirmed = {
            'message_id': 'history-confirm', 'message_type': 'group', 'group_id': gate.PREVIEW_GROUP_ID,
            'sender': {'user_id': gate.APPROVER_USER_ID}, 'time': 1140,
            'message': [{'type': 'reply', 'data': {'id': '123'}}, {'type': 'text', 'data': {'text': gate.APPROVAL_TEXT}}],
        }
        paused = {**confirmed, 'message_id': 'history-pause', 'time': 1150,
                  'message': [{'type': 'reply', 'data': {'id': '123'}}, {'type': 'text', 'data': {'text': '先暂停'}}]}
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        client = _ReceiptClient([_receipt('123', text, images), confirmed, paused])
        with patch.object(gate, 'get_snowluma_client', return_value=client), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            assert gate.sweep_due_gates(now_epoch=99999)['dispatched_run_ids'] == []
        stored = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']
        assert stored['status'] == 'paused'


def test_crashed_preview_send_intent_retries_once_after_complete_history_proves_absence() -> None:
    sent: list[str] = []
    def recovered_send(group_id, *_args, **_kwargs):
        sent.append(group_id)
        return {'success': True, 'message_id': 'recovered-preview'}
    with _sandbox(recovered_send) as root:
        state, text, images = _unknown_preview_state('NOTICE')
        state['status'] = 'preview_sending'
        state['preview_delivery'] = {'status': 'sending', 'result': {}}
        state['preview_attempt_count'] = 1
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        with patch.object(gate, 'get_snowluma_client', return_value=_ReceiptClient([])), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            result = gate.sweep_due_gates(now_epoch=2000)
        assert result['retried_preview_run_ids'] == ['receipt-run']
        stored = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']
        assert stored['status'] == 'pending'
        assert stored['preview_message_id'] == 'recovered-preview'
        assert stored['preview_attempt_count'] == 2
        assert sent == [gate.PREVIEW_GROUP_ID]


def test_crashed_preview_waits_for_full_receipt_window_and_never_retries_after_second_attempt() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('recovery boundary must not send')
    with _sandbox(no_send) as root:
        state, _text, _images = _unknown_preview_state('NOTICE')
        state.update({'status': 'preview_sending', 'preview_delivery': {'status': 'sending', 'result': {}},
                      'preview_attempt_count': gate.MAX_AUTOMATIC_PREVIEW_ATTEMPTS})
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        client = _ReceiptClient([])
        with patch.object(gate, 'get_snowluma_client', return_value=client), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            before = gate.sweep_due_gates(now_epoch=1200)
            after = gate.sweep_due_gates(now_epoch=2000)
        assert before['failed_absent_preview_run_ids'] == []
        assert after['failed_absent_preview_run_ids'] == ['receipt-run']
        stored = json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']
        assert stored['status'] == 'failed'
        assert stored['preview_delivery']['status'] == 'failed'


def test_incomplete_history_page_cannot_prove_preview_absent() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('truncated history must not trigger resend')
    with _sandbox(no_send) as root:
        state, _text, _images = _unknown_preview_state('NOTICE')
        state.update({'status': 'preview_sending', 'preview_delivery': {'status': 'sending', 'result': {}},
                      'preview_attempt_count': 1})
        recent = [_receipt(str(index), f'other-{index}', 0, when=1500 + index) for index in range(gate.RECEIPT_HISTORY_COUNT)]
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        with patch.object(gate, 'get_snowluma_client', return_value=_ReceiptClient(recent)), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            result = gate.sweep_due_gates(now_epoch=2000)
        assert result['retried_preview_run_ids'] == []
        assert json.loads((root / 'pending.json').read_text(encoding='utf-8'))['gates']['receipt-run']['status'] == 'preview_sending'


def test_stale_absent_preview_is_closed_without_replaying_old_launch_notice() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('stale launch notice must not be replayed')
    with _sandbox(no_send) as root:
        state, _text, _images = _unknown_preview_state('NOTICE')
        state.update({'status': 'preview_sending', 'preview_delivery': {'status': 'sending', 'result': {}},
                      'preview_attempt_count': 1})
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        now = state['preview_request_started_at_epoch'] + gate.PREVIEW_AUTOMATIC_RECOVERY_MAX_AGE_SECONDS + 1
        with patch.object(gate, 'get_snowluma_client', return_value=_ReceiptClient([])), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            result = gate.sweep_due_gates(now_epoch=now)
        assert result['retried_preview_run_ids'] == []
        assert result['failed_absent_preview_run_ids'] == ['receipt-run']


def test_recovered_receipt_replaces_failed_run_delivery_mirror() -> None:
    def no_send(*_args, **_kwargs):
        raise AssertionError('receipt recovery must not resend')
    with _sandbox(no_send) as root:
        state, text, images = _unknown_preview_state('NOTICE')
        delivery_path = root / 'delivery.json'
        delivery_path.write_text(json.dumps({'ok': False, 'status': 'failed',
            'preview_delivery': {'status': 'unknown', 'result': {'error': 'timed out'}},
            'unknown_group_ids': [gate.PREVIEW_GROUP_ID]}), encoding='utf-8')
        state['delivery_path'] = str(delivery_path)
        (root / 'pending.json').write_text(json.dumps({'version': 2, 'gates': {'receipt-run': state}}), encoding='utf-8')
        with patch.object(gate, 'get_snowluma_client', return_value=_ReceiptClient([_receipt('123', text, images)])), patch.object(gate, 'read_snowluma_account_state', return_value={'active_self_id': 'bot'}):
            assert gate.sweep_due_gates(now_epoch=2000)['reconciled_preview_run_ids'] == ['receipt-run']
        mirror = json.loads(delivery_path.read_text(encoding='utf-8'))
        assert mirror['ok'] is True and mirror['pending_approval'] is True
        assert mirror['status'] == 'pending' and mirror['unknown_group_ids'] == []
        assert mirror['preview_delivery']['status'] == 'sent'
        assert mirror['preview_message_id'] == '123'
        assert 'error' not in mirror['preview_delivery']['result']
