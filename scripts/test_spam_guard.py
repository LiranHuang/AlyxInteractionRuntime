from __future__ import annotations

import tempfile
from pathlib import Path

from qq_agent_service.app import spam_guard


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, exc_type, exc, tb):
        setattr(self.obj, self.name, self.old)


def _run_with_state(fn):
    with tempfile.TemporaryDirectory() as tmp:
        state_path = Path(tmp) / 'spam_guard.json'
        with Patch(spam_guard, 'STATE_PATH', state_path), Patch(spam_guard, 'is_deputy_or_above', lambda _uid: False):
            fn()


def test_high_frequency_warns_then_mutes() -> None:
    def scenario() -> None:
        warnings: list[dict] = []
        mutes: list[dict] = []
        audits: list[tuple[str, dict]] = []

        def warn(group_id: str, user_id: str, text: str, context: dict) -> dict:
            warnings.append({'group_id': group_id, 'user_id': user_id, 'text': text, 'context': context})
            return {'success': True}

        def mute(group_id: str, user_id: str, duration_seconds: int, context: dict) -> dict:
            mutes.append({'group_id': group_id, 'user_id': user_id, 'duration_seconds': duration_seconds, 'context': context})
            return {'ok': True}

        for i in range(spam_guard.HIGH_FREQUENCY_MESSAGE_COUNT - 1):
            result = spam_guard.check_and_apply_group_spam_guard(
                group_id='111',
                user_id='222',
                text=f'短消息{i}',
                message_id=f'm{i}',
                now=1000 + i,
                sender_role='member',
                self_id='999',
                send_warning=warn,
                mute_user=mute,
                audit_func=lambda event, **fields: audits.append((event, fields)),
            )
            assert result['action'] == 'allow'

        warned = spam_guard.check_and_apply_group_spam_guard(
            group_id='111',
            user_id='222',
            text='触发警告',
            message_id='m-warn',
            now=1005,
            sender_role='member',
            self_id='999',
            send_warning=warn,
            mute_user=mute,
            audit_func=lambda event, **fields: audits.append((event, fields)),
        )
        assert warned['handled'] is True
        assert warned['action'] == 'warn'
        assert warned['reason'] == 'high_frequency'
        assert len(warnings) == 1
        assert not mutes

        muted = spam_guard.check_and_apply_group_spam_guard(
            group_id='111',
            user_id='222',
            text='继续刷屏',
            message_id='m-mute',
            now=1006,
            sender_role='member',
            self_id='999',
            send_warning=warn,
            mute_user=mute,
            audit_func=lambda event, **fields: audits.append((event, fields)),
        )
        assert muted['handled'] is True
        assert muted['action'] == 'mute'
        assert muted['reason'] == 'high_frequency'
        assert len(mutes) == 1
        assert mutes[0]['group_id'] == '111'
        assert mutes[0]['user_id'] == '222'
        assert mutes[0]['duration_seconds'] == spam_guard.MUTE_SECONDS
        assert any(event == 'spam_guard_muted' for event, _ in audits)

    _run_with_state(scenario)


def test_repeated_same_message_warns_then_mutes() -> None:
    def scenario() -> None:
        warnings: list[dict] = []
        mutes: list[dict] = []

        for i in range(spam_guard.REPEAT_MESSAGE_COUNT - 2):
            result = spam_guard.check_and_apply_group_spam_guard(
                group_id='111',
                user_id='333',
                text='同一句话',
                message_id=f'r{i}',
                now=2000 + i * 6,
                sender_role='member',
                self_id='999',
                send_warning=lambda *args: warnings.append({'args': args}) or {'success': True},
                mute_user=lambda *args: mutes.append({'args': args}) or {'ok': True},
                audit_func=lambda *_args, **_fields: None,
            )
            assert result['action'] == 'allow'

        before_threshold = spam_guard.check_and_apply_group_spam_guard(
            group_id='111',
            user_id='333',
            text='同一句话',
            message_id='r-before-threshold',
            now=2000 + (spam_guard.REPEAT_MESSAGE_COUNT - 2) * 6,
            sender_role='member',
            self_id='999',
            send_warning=lambda *args: warnings.append({'args': args}) or {'success': True},
            mute_user=lambda *args: mutes.append({'args': args}) or {'ok': True},
            audit_func=lambda *_args, **_fields: None,
        )
        assert before_threshold['action'] == 'allow'
        assert len(warnings) == 0

        warned = spam_guard.check_and_apply_group_spam_guard(
            group_id='111',
            user_id='333',
            text='同一句话',
            message_id='r-warn',
            now=2000 + (spam_guard.REPEAT_MESSAGE_COUNT - 1) * 6,
            sender_role='member',
            self_id='999',
            send_warning=lambda *args: warnings.append({'args': args}) or {'success': True},
            mute_user=lambda *args: mutes.append({'args': args}) or {'ok': True},
            audit_func=lambda *_args, **_fields: None,
        )
        assert warned['action'] == 'warn'
        assert warned['reason'] == 'repeat_message'
        assert len(warnings) == 1

        muted = spam_guard.check_and_apply_group_spam_guard(
            group_id='111',
            user_id='333',
            text='同一句话',
            message_id='r-mute',
            now=2001 + (spam_guard.REPEAT_MESSAGE_COUNT - 1) * 6,
            sender_role='member',
            self_id='999',
            send_warning=lambda *args: warnings.append({'args': args}) or {'success': True},
            mute_user=lambda *args: mutes.append({'args': args}) or {'ok': True},
            audit_func=lambda *_args, **_fields: None,
        )
        assert muted['action'] == 'mute'
        assert muted['reason'] == 'repeat_message'
        assert len(mutes) == 1

    _run_with_state(scenario)


def test_admins_and_self_are_exempt() -> None:
    def scenario() -> None:
        warnings: list[dict] = []
        mutes: list[dict] = []
        for i in range(spam_guard.HIGH_FREQUENCY_MESSAGE_COUNT + 3):
            admin_result = spam_guard.check_and_apply_group_spam_guard(
                group_id='111',
                user_id='444',
                text=f'admin{i}',
                message_id=f'a{i}',
                now=3000 + i,
                sender_role='admin',
                self_id='999',
                send_warning=lambda *args: warnings.append({'args': args}) or {'success': True},
                mute_user=lambda *args: mutes.append({'args': args}) or {'ok': True},
                audit_func=lambda *_args, **_fields: None,
            )
            self_result = spam_guard.check_and_apply_group_spam_guard(
                group_id='111',
                user_id='999',
                text=f'self{i}',
                message_id=f's{i}',
                now=3000 + i,
                sender_role='member',
                self_id='999',
                send_warning=lambda *args: warnings.append({'args': args}) or {'success': True},
                mute_user=lambda *args: mutes.append({'args': args}) or {'ok': True},
                audit_func=lambda *_args, **_fields: None,
            )
            assert admin_result['action'] == 'allow'
            assert admin_result['exempt'] is True
            assert self_result['action'] == 'allow'
            assert self_result['exempt'] is True
        assert not warnings
        assert not mutes

    _run_with_state(scenario)


def main() -> None:
    test_high_frequency_warns_then_mutes()
    test_repeated_same_message_warns_then_mutes()
    test_admins_and_self_are_exempt()
    print('OK: spam guard warns and mutes repeated/high-frequency group messages')


if __name__ == '__main__':
    main()
