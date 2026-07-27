from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile

os.environ.setdefault('QQAGENT_ADMIN_TOKEN', 'unit-admin-token')

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'qq_agent_service'))
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from app import main as admin_main
from qq_agent_service.app import memory_offline_organizer, memory_tool_api


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        review_path = base / 'review.jsonl'
        review_audit = base / 'review_audit.jsonl'
        tool_audit = base / 'tool_audit.jsonl'
        review_path.write_text(
            json.dumps(
                {
                    'candidate_id': 'profile_test_admin_1',
                    'candidate_type': 'profile_item',
                    'status': 'pending_review',
                    'user_id': '534612161',
                    'text': '主人偏好短回复和验证证据',
                    'confidence': 0.86,
                    'source': 'unit',
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + '\n',
            encoding='utf-8',
        )

        original_cfg = dict(admin_main.CFG)
        original_review = memory_offline_organizer.review_queue_path
        original_review_audit = memory_offline_organizer.review_audit_path
        original_tool_audit = memory_tool_api.audit_log_path
        original_apply_approved = memory_offline_organizer.apply_approved_profile_candidates
        try:
            admin_main.CFG['admin'] = {'enabled': True, 'local_only': False}
            memory_offline_organizer.review_queue_path = lambda: review_path  # type: ignore[assignment]
            memory_offline_organizer.review_audit_path = lambda: review_audit  # type: ignore[assignment]
            memory_tool_api.audit_log_path = lambda: tool_audit  # type: ignore[assignment]
            memory_offline_organizer.apply_approved_profile_candidates = lambda: {'applied': 1, 'skipped': 0}  # type: ignore[assignment]

            client = TestClient(admin_main.app)
            denied = client.get('/admin/api/memory-review/candidates')
            assert denied.status_code == 401

            headers = {'X-QQAgent-Admin-Token': 'unit-admin-token'}
            home = client.get('/admin', headers=headers)
            assert home.status_code == 200
            assert 'tabMemoryReview' in home.text
            assert '/admin/api/memory-review/candidates' in home.text
            assert '/admin/memory-review/api?' not in home.text

            listed = client.get('/admin/api/memory-review/candidates?status=pending_review&limit=5', headers=headers)
            assert listed.status_code == 200
            data = listed.json()
            assert data['ok'] is True
            assert data['returned'] == 1
            assert data['candidates'][0]['candidate_id'] == 'profile_test_admin_1'

            reviewed = client.post(
                '/admin/api/memory-review/review',
                headers=headers,
                json={
                    'actor_user_id': '534612161',
                    'candidate_ids': ['profile_test_admin_1'],
                    'action': 'approve',
                    'reason': 'unit',
                    'apply_approved': True,
                },
            )
            assert reviewed.status_code == 200
            payload = reviewed.json()
            assert payload['review']['updated'] == 1
            assert payload['applied']['applied'] == 1
            rows = [json.loads(line) for line in review_path.read_text(encoding='utf-8').splitlines()]
            assert rows[0]['status'] == 'approved'
        finally:
            admin_main.CFG.clear()
            admin_main.CFG.update(original_cfg)
            memory_offline_organizer.review_queue_path = original_review  # type: ignore[assignment]
            memory_offline_organizer.review_audit_path = original_review_audit  # type: ignore[assignment]
            memory_tool_api.audit_log_path = original_tool_audit  # type: ignore[assignment]
            memory_offline_organizer.apply_approved_profile_candidates = original_apply_approved  # type: ignore[assignment]


if __name__ == '__main__':
    main()
