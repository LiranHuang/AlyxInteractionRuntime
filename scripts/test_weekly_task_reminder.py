from datetime import datetime, timezone
from pathlib import Path
import json
import runpy
import tempfile
from unittest.mock import Mock, patch

# Reuse the existing isolated weekly-plugin configuration bootstrap.
_bootstrap = runpy.run_path(str(Path(__file__).with_name('test_weekly_report_qqma_raw_image_parse.py')))
from plugins.weekly_legion_report import runtime as weekly


def test_weekly_upload_reminder_schedule_and_persistent_receipt():
    with tempfile.TemporaryDirectory() as td, \
         patch.object(weekly, 'STATE_BASE', Path(td)), \
         patch.object(weekly, '_load_alyx_cfg', return_value={'weekly_report': {'upload_reminder_group_id': '469117293'}}), \
         patch.object(weekly, 'is_feature_enabled', return_value=True), \
         patch.object(weekly, 'active_snowluma_account_id', return_value='2267236706'), \
         patch.object(weekly, '_log'), \
         patch.object(weekly, 'send_group_segments', return_value={'success': True, 'message_id': 'receipt-1', 'retcode': 0}) as send:
        before = datetime(2026, 11, 16, 5, 59, tzinfo=timezone.utc)
        due = datetime(2026, 11, 16, 6, 0, tzinfo=timezone.utc)
        assert weekly.run_weekly_upload_reminder(before)['status'] == 'not_due'
        send.assert_not_called()
        assert weekly.run_weekly_upload_reminder(due)['status'] == 'sent'
        args = send.call_args
        assert args.args[0] == '469117293'
        assert args.args[1][0] == {'type': 'at', 'data': {'qq': 'all'}}
        assert '每周任务上传提醒' in args.args[1][1]['data']['text']
        receipt = json.loads((Path(td) / '469117293/upload_reminder.json').read_text())
        assert receipt['scheduled_at'] == '2026-11-16T14:00:00+08:00'
        assert receipt['message_id'] == 'receipt-1'
        # No in-memory sent set: a fresh call reads the durable receipt.
        assert weekly.run_weekly_upload_reminder(datetime(2026, 11, 18, tzinfo=timezone.utc))['status'] == 'sent'
        assert send.call_count == 1
        assert weekly.run_weekly_upload_reminder(datetime(2026, 11, 23, 5, 59, tzinfo=timezone.utc))['status'] == 'not_due'
        assert weekly.run_weekly_upload_reminder(datetime(2026, 11, 23, 8, tzinfo=timezone.utc))['status'] == 'sent'
        assert send.call_count == 2  # Catch up this week's missed Monday only.


def test_weekly_upload_reminder_retry_and_ambiguous_delivery():
    due = datetime(2026, 11, 16, 6, 0, tzinfo=timezone.utc)
    with tempfile.TemporaryDirectory() as td, \
         patch.object(weekly, 'STATE_BASE', Path(td)), \
         patch.object(weekly, '_load_alyx_cfg', return_value={'weekly_report': {'upload_reminder_group_id': '469117293'}}), \
         patch.object(weekly, 'is_feature_enabled', return_value=True), \
         patch.object(weekly, 'active_snowluma_account_id', return_value='2267236706'), \
         patch.object(weekly, '_log'), \
         patch.object(weekly, 'send_group_segments') as send:
        send.return_value = {'success': False, 'retcode': 1200}
        for _ in range(3):
            assert weekly.run_weekly_upload_reminder(due)['status'] == 'failed'
        assert weekly.run_weekly_upload_reminder(due)['status'] == 'attempts_exhausted'
        assert send.call_count == 3
        next_week = datetime(2026, 11, 23, 6, tzinfo=timezone.utc)
        send.return_value = {'success': False, 'delivery_status_unknown': True}
        assert weekly.run_weekly_upload_reminder(next_week)['status'] == 'unknown'
        assert weekly.run_weekly_upload_reminder(next_week)['status'] == 'unknown'
        assert send.call_count == 4
        path = Path(td) / '469117293/upload_reminder.json'
        state = json.loads(path.read_text())
        state['status'] = 'sending'
        path.write_text(json.dumps(state))
        assert weekly.run_weekly_upload_reminder(next_week)['status'] == 'sending'
        assert send.call_count == 4
        with patch.object(weekly, 'active_snowluma_account_id', return_value=''):
            assert weekly.run_weekly_upload_reminder(next_week)['status'] == 'waiting_account'
        with patch.object(weekly, '_load_alyx_cfg', return_value={'weekly_report': {}}):
            assert weekly.run_weekly_upload_reminder(next_week)['status'] == 'disabled'


def test_existing_weekly_scheduler_calls_upload_reminder():
    stop = Mock()
    stop.is_set.side_effect = [False, True]
    with patch.object(weekly, '_AUTO_FINALIZE_STOP', stop), \
         patch.object(weekly, '_weekly_auto_finalize_enabled', return_value=False), \
         patch.object(weekly, 'run_weekly_upload_reminder') as reminder:
        weekly._auto_finalize_loop()
        reminder.assert_called_once_with()
        stop.wait.assert_called_once_with(60)


if __name__ == '__main__':
    test_weekly_upload_reminder_schedule_and_persistent_receipt()
    test_weekly_upload_reminder_retry_and_ambiguous_delivery()
    test_existing_weekly_scheduler_calls_upload_reminder()
    print('PASS: Monday Shanghai schedule, @all payload, durable dedupe, retry and AIR scheduler integration')
