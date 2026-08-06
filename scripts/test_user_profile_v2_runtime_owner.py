from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app import user_profile_service as ups
from qq_agent_service.app.qqma_memory_v2 import build_l3_user_profile as l3


def test_runtime_profile_writes_only_to_user_profile_v2_and_preserves_l3_sections() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old_roots = (ups.PROFILE_ROOT, ups.ARCHIVE_ROOT, ups.LOG_PATH)
        ups.PROFILE_ROOT = root / 'user_profile_v2'
        ups.ARCHIVE_ROOT = root / 'archive' / 'user_profile_v2'
        ups.LOG_PATH = root / 'qqagent.log'
        try:
            uid = '10001'
            v2_path = ups.PROFILE_ROOT / f'{uid}.json'
            v2_path.parent.mkdir(parents=True)
            v2_path.write_text(
                json.dumps(
                    {
                        'schema_version': l3.SCHEMA_VERSION,
                        'user_id': uid,
                        'identity': [{'text': '显示名为 Leon', 'confidence': 0.8}],
                        'preferences': [],
                        'boundaries': [],
                        'relationships': [],
                        'stable_facts': [],
                        'conflicts': [],
                        'evidence': {},
                    },
                    ensure_ascii=False,
                ),
                encoding='utf-8',
            )

            profile = ups.load_user_profile(uid)
            profile['affinity']['score'] = 66
            profile['affinity']['affinity_score'] = 66
            profile['wotb']['bound_nickname'] = 'RuntimeNick'
            ups.save_user_profile(profile)

            saved = json.loads(v2_path.read_text(encoding='utf-8'))
            assert saved['identity'][0]['text'] == '显示名为 Leon'
            assert saved['runtime_profile_schema_version'] == ups.RUNTIME_PROFILE_SCHEMA_VERSION
            assert saved['runtime_profile']['affinity']['score'] == 66
            assert saved['runtime_profile']['wotb']['bound_nickname'] == 'RuntimeNick'
            loaded = ups.load_user_profile(uid)
            assert loaded['affinity']['score'] == 66
            assert loaded['wotb']['bound_nickname'] == 'RuntimeNick'
        finally:
            ups.PROFILE_ROOT, ups.ARCHIVE_ROOT, ups.LOG_PATH = old_roots


def test_missing_profile_creates_v2_runtime_profile_without_legacy_owner() -> None:
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old_roots = (ups.PROFILE_ROOT, ups.ARCHIVE_ROOT, ups.LOG_PATH)
        ups.PROFILE_ROOT = root / 'user_profile_v2'
        ups.ARCHIVE_ROOT = root / 'archive' / 'user_profile_v2'
        ups.LOG_PATH = root / 'qqagent.log'
        try:
            uid = '10002'
            profile = ups.load_user_profile(uid)
            assert profile['user_id'] == uid
            assert profile['affinity']['score'] == 50
            saved = json.loads((ups.PROFILE_ROOT / f'{uid}.json').read_text(encoding='utf-8'))
            assert saved['schema_version'] == ups.V2_PROFILE_SCHEMA_VERSION
            assert saved['runtime_profile']['user_id'] == uid
            assert saved['source']['runtime_owner'] == 'user_profile_service.py'
            assert saved['source']['legacy_user_profiles_active'] is False
            assert not hasattr(ups, 'LEGACY_PROFILE_ROOT')
        finally:
            ups.PROFILE_ROOT, ups.ARCHIVE_ROOT, ups.LOG_PATH = old_roots


def test_l3_rebuild_preserves_v2_runtime_profile() -> None:
    existing = {
        'schema_version': l3.SCHEMA_VERSION,
        'user_id': '10003',
        'runtime_profile_schema_version': ups.RUNTIME_PROFILE_SCHEMA_VERSION,
        'runtime_profile': {
            'user_id': '10003',
            'affinity': {'score': 82, 'affinity_score': 82, 'trust_score': 70},
            'wotb': {'bound_nickname': 'KeepRuntime'},
        },
        'identity': [],
        'preferences': [],
        'boundaries': [],
        'relationships': [],
        'stable_facts': [],
        'conflicts': [],
        'evidence': {},
    }
    profile = l3._base_profile(existing=existing, user_id='10003', updated_at='2026-08-04T10:00:00+02:00')
    assert profile['runtime_profile_schema_version'] == ups.RUNTIME_PROFILE_SCHEMA_VERSION
    assert profile['runtime_profile']['affinity']['score'] == 82
    assert profile['runtime_profile']['wotb']['bound_nickname'] == 'KeepRuntime'


def main() -> None:
    test_runtime_profile_writes_only_to_user_profile_v2_and_preserves_l3_sections()
    test_missing_profile_creates_v2_runtime_profile_without_legacy_owner()
    test_l3_rebuild_preserves_v2_runtime_profile()


if __name__ == '__main__':
    main()
