from __future__ import annotations

import tempfile
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'qq_agent_service'))

from qq_agent_service.app import user_recent_context_service as recent_service
from qq_agent_service.app import router
from qq_agent_service.app.openclaw_persistent_backend import _user_recent_context_lines


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        recent_service.get_qqmanager_memory_root = lambda: Path(tmp)  # type: ignore[assignment]

        recent_service.record_user_recent_context(
            '534612161',
            group_id='1072756612',
            scene='group',
            role='user',
            text='测试 message id 写入',
            message_id='2072926756',
        )
        recent_service.record_user_recent_context(
            '534612161',
            group_id='1072756612',
            scene='group',
            role='assistant',
            text='没有发送回执 id 的本地记录',
        )

        ctx = recent_service.get_user_recent_context('534612161', limit=8)
        entries = ctx.get('entries') or []
        assert entries[0].get('message_id') == '2072926756', 'user recent inbound message_id should be persisted'
        assert 'message_id' not in entries[1], 'missing ids should not be fabricated for assistant turns'

        payload = {
            'current_speaker': {'user_id': '534612161'},
            'current_user_message': '另一条当前消息',
            'user_recent_context': ctx,
        }
        rendered = '\n'.join(_user_recent_context_lines(payload))
        assert 'message_id=2072926756' in rendered, 'user recent renderer should expose persisted message_id'
        assert 'message_id=; text=没有发送回执 id 的本地记录' in rendered, 'renderer should keep blank only when storage has no id'

        captured: dict[str, str] = {}
        router.append_turn = lambda *args, **kwargs: None  # type: ignore[assignment]
        router.record_group_recent_context = lambda *args, **kwargs: None  # type: ignore[assignment]
        router.record_user_recent_context = lambda *args, **kwargs: captured.update({'message_id': str(kwargs.get('message_id') or '')})  # type: ignore[assignment]
        router._append_conversation_turn('534612161', '1072756612', 'user', 'router 写入口透传', message_id='1440273785')
        assert captured.get('message_id') == '1440273785', 'router canonical append path should pass inbound message_id into user recent context'


if __name__ == '__main__':
    main()
