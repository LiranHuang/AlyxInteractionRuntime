from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from app.adapters.snowluma_inbound import normalize_snowluma_event
from alyx_interaction_runtime.app.conversation_archive import archive_admitted_message, conversation_archive_root
from alyx_interaction_runtime.app.snowluma_account_runtime import active_snowluma_account_id, read_snowluma_account_state
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from alyx_interaction_runtime.app.time_service import BEIJING_TZ


def _message_day(message: dict[str, Any]) -> date | None:
    try:
        return datetime.fromtimestamp(float(message.get('time') or 0), tz=timezone.utc).astimezone(BEIJING_TZ).date()
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _history_messages(result: dict[str, Any]) -> list[dict[str, Any]]:
    body = result.get('body') if isinstance(result.get('body'), dict) else {}
    data = body.get('data') if isinstance(body.get('data'), dict) else {}
    messages = data.get('messages') if isinstance(data.get('messages'), list) else []
    return [dict(item) for item in messages if isinstance(item, dict)]


def fetch_group_window(
    group_id: str,
    start_date: date,
    end_date: date,
    *,
    max_pages: int = 200,
    page_size: int = 100,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    client = get_snowluma_client()
    cursor = 0
    reverse_order = False
    seen: dict[str, dict[str, Any]] = {}
    complete = False
    error = ''
    pages = 0
    oldest_day: date | None = None
    newest_day: date | None = None
    while pages < max_pages:
        result = client.call_api(
            'get_group_msg_history',
            {
                'group_id': int(group_id),
                'message_id': int(cursor or 0),
                'count': int(page_size),
                'reverse_order': bool(reverse_order),
            },
            timeout=30,
        )
        pages += 1
        if not bool(result.get('ok')):
            error = str(result.get('error') or 'history_api_failed')
            break
        page = _history_messages(result)
        if not page:
            complete = True
            break
        for message in page:
            message_id = str(message.get('message_id') or '').strip()
            if message_id:
                seen[message_id] = message
            day = _message_day(message)
            if day is not None:
                oldest_day = day if oldest_day is None or day < oldest_day else oldest_day
                newest_day = day if newest_day is None or day > newest_day else newest_day
        if oldest_day is not None and oldest_day <= start_date:
            complete = True
            break
        oldest = min(
            page,
            key=lambda item: (float(item.get('time') or 0), str(item.get('message_id') or '')),
        )
        next_cursor = int(oldest.get('message_id') or 0)
        if not next_cursor or (reverse_order and next_cursor == cursor):
            error = 'history_cursor_stalled'
            break
        cursor = next_cursor
        reverse_order = True
    else:
        error = 'history_page_limit_reached'

    selected = [
        message
        for message in seen.values()
        if (day := _message_day(message)) is not None and start_date <= day <= end_date
    ]
    selected.sort(key=lambda item: (float(item.get('time') or 0), str(item.get('message_id') or '')))
    receipt = {
        'contract': 'air-conversation-archive-backfill-receipt.v1',
        'group_id': str(group_id),
        'start_date': start_date.isoformat(),
        'end_date': end_date.isoformat(),
        'complete': complete,
        'error': error,
        'pages': pages,
        'fetched_unique_messages': len(seen),
        'selected_messages': len(selected),
        'oldest_date': oldest_day.isoformat() if oldest_day else '',
        'newest_date': newest_day.isoformat() if newest_day else '',
    }
    return selected, receipt


def _write_receipt(account_id: str, receipt: dict[str, Any], *, root: Path) -> Path:
    target = root / '_coverage' / account_id / 'group' / str(receipt['group_id']) / f"{receipt['start_date']}_{receipt['end_date']}.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(target)
    return target


def backfill_group(
    group_id: str,
    start_date: date,
    end_date: date,
    *,
    max_pages: int = 200,
    page_size: int = 200,
) -> dict[str, Any]:
    account_id = active_snowluma_account_id()
    if not account_id:
        raise RuntimeError('active_snowluma_account_required')
    messages, receipt = fetch_group_window(
        group_id,
        start_date,
        end_date,
        max_pages=max_pages,
        page_size=max(1, min(200, int(page_size))),
    )
    generation = int(read_snowluma_account_state().get('generation') or 0)
    written = 0
    duplicates = 0
    for message in messages:
        event = dict(message)
        event.update({
            'post_type': 'message',
            'message_type': 'group',
            'group_id': int(group_id),
            'self_id': account_id,
            'account_id': account_id,
            '_alyx_transport': 'snowluma',
        })
        envelope = normalize_snowluma_event(event, 'qq.group.message')
        metadata = envelope.setdefault('metadata', {})
        metadata['ingress_transport'] = 'snowluma_history'
        metadata['snowluma_account_generation'] = generation
        result = archive_admitted_message(envelope)
        written += int(bool(result.get('written')))
        duplicates += int(bool(result.get('duplicate')))
    receipt.update({
        'account_id': account_id,
        'written_messages': written,
        'duplicate_messages': duplicates,
        'recorded_at': datetime.now(timezone.utc).isoformat(),
    })
    receipt_path = _write_receipt(account_id, receipt, root=conversation_archive_root())
    receipt['receipt_path'] = str(receipt_path)
    return receipt


def main() -> int:
    parser = argparse.ArgumentParser(description='Backfill canonical AIR conversation archive from SnowLuma history.')
    parser.add_argument('--group', action='append', required=True, dest='groups')
    parser.add_argument('--start-date', required=True)
    parser.add_argument('--end-date', required=True)
    parser.add_argument('--max-pages', type=int, default=200)
    parser.add_argument('--page-size', type=int, default=200)
    args = parser.parse_args()
    start_date = date.fromisoformat(args.start_date)
    end_date = date.fromisoformat(args.end_date)
    if end_date < start_date:
        raise SystemExit('end_date_before_start_date')
    receipts = [
        backfill_group(
            str(group_id),
            start_date,
            end_date,
            max_pages=max(1, int(args.max_pages)),
            page_size=max(1, min(200, int(args.page_size))),
        )
        for group_id in args.groups
    ]
    print(json.dumps({'receipts': receipts}, ensure_ascii=False, indent=2))
    return 0 if all(bool(item.get('complete')) for item in receipts) else 2


if __name__ == '__main__':
    raise SystemExit(main())
