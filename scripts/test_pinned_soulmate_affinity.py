#!/usr/bin/env python3
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = ROOT / 'qq_agent_service'
for path in (ROOT, SERVICE):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from qq_agent_service.app import user_profile_service as ups


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        with Patch(ups, 'PROFILE_ROOT', root / 'profiles'), Patch(ups, 'LOG_PATH', root / 'qqagent.log'):
            pinned = ups.load_user_profile('534612161')
            assert pinned['affinity']['score'] == 101
            assert pinned['affinity']['level'] == 'soulmate'
            ret = ups.apply_affinity_delta('534612161', -3, 0.99, 'test', 'negative test', message_id='m1')
            assert ret == {'updated': False, 'reason': 'pinned_soulmate', 'new_score': 101, 'level': 'soulmate'}
            pinned = ups.load_user_profile('534612161')
            assert pinned['affinity']['score'] == 101
            assert pinned['affinity']['level'] == 'soulmate'
            normal = ups.set_affinity_score('123', 101)
            assert normal['new_score'] == 100
            assert normal['level'] == 'best_friend'
    print('OK: pinned soulmate affinity is fixed for 534612161 only')


if __name__ == '__main__':
    main()
