#!/usr/bin/env python3
from __future__ import annotations

from qq_agent_service.app import router
from qq_agent_service.app.acl import parse_acl_command


class Patch:
    def __init__(self, obj, name, value):
        self.obj = obj
        self.name = name
        self.value = value
        self.old = getattr(obj, name)

    def __enter__(self):
        setattr(self.obj, self.name, self.value)
        return self

    def __exit__(self, *_):
        setattr(self.obj, self.name, self.old)


def test_natural_acl_list_query_parses_division_target() -> None:
    assert parse_acl_command('查一下现在HH-L团长是谁，有多少团副')[:2] == ('list', 'HH-L')
    assert parse_acl_command('查一下现在HHC-L团长是谁，有多少团副')[:2] == ('list', 'HHC-L')
    assert parse_acl_command('干部列表 L团')[:2] == ('list', 'L团')


def test_at_natural_acl_list_query_is_handled_locally_not_forwarded_to_qqma() -> None:
    calls: list[dict] = []
    with (
        Patch(router, 'acl_summary', lambda target=None: calls.append({'target': target}) or f'ACL:{target}'),
        Patch(router, 'is_feature_enabled', lambda *a, **k: False),
        Patch(router, 'generate_model_reply', lambda *a, **k: (_ for _ in ()).throw(AssertionError('should not forward to QQMA'))),
    ):
        reply, events = router.handle_message(
            'group',
            '534612161',
            '111840729',
            '查一下现在HH-L团长是谁，有多少团副',
            message_id='acl-natural-list',
            raw_text='@2267236706 查一下现在HH-L团长是谁，有多少团副',
            message_segments=[{'type': 'at', 'data': {'qq': '2267236706'}}, {'type': 'text', 'data': {'text': ' 查一下现在HH-L团长是谁，有多少团副'}}],
        )
    assert reply == 'ACL:HH-L'
    assert calls == [{'target': 'HH-L'}]
    assert any(e.get('event_type') == 'acl_list_query_handled' for e in events)


if __name__ == '__main__':
    test_natural_acl_list_query_parses_division_target()
    test_at_natural_acl_list_query_is_handled_locally_not_forwarded_to_qqma()
    print('OK: ACL natural list query routing verified')
