import json
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from alyx_interaction_runtime.app import qqma_session_routes
from alyx_interaction_runtime.app.qqma_session_routes import all_routes, route_key_for, session_key_for_route


def test_group_route_shared_by_group_id():
    assert route_key_for('group', '469117293', '111') == 'group:469117293'
    assert route_key_for('group', '469117293', '222') == 'group:469117293'
    assert session_key_for_route('group:469117293') == session_key_for_route('group:469117293')
    assert session_key_for_route('group:469117293').startswith('agent:qqmanageragent:qqbot:group:469117293')


def test_private_route_by_user_id():
    assert route_key_for('private', '', '111') == 'private:111'
    assert route_key_for('private', '', '222') == 'private:222'
    assert session_key_for_route('private:111') != session_key_for_route('private:222')
    assert session_key_for_route('private:111').startswith('agent:qqmanageragent:qqbot:direct:111')


def test_private_recharge_lane_isolated_from_main_private_route():
    normal = route_key_for('private', '', '111')
    recharge = route_key_for('private', '', '111', 'recharge')
    assert normal == 'private:111'
    assert recharge == 'private:111:recharge'
    assert session_key_for_route(normal) != session_key_for_route(recharge)
    assert ':direct:111:thread:recharge' in session_key_for_route(recharge)


def test_session_reset_preserves_openclaw_identity_shape():
    normal = session_key_for_route('private:user:with spaces')
    reset = session_key_for_route('private:user:with spaces', 'generation-2')
    assert ':qqbot:direct:user:thread:with-spaces' in normal
    assert reset.startswith(normal)
    assert ':reset:' in reset


def test_observed_group_route_reuses_main_group_session():
    normal = route_key_for('group', '469117293', '111')
    observed = route_key_for('group', '469117293', '111', 'observed_chat_abc123')
    assert normal == 'group:469117293'
    assert observed == normal
    assert session_key_for_route(observed) == session_key_for_route(normal)


def test_group_route_pending_run_is_detected_until_completed():
    with tempfile.TemporaryDirectory() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            route = qqma_session_routes.activate_route_polling(
                scene='group',
                group_id='111840729',
                user_id='1351832451',
                session_id=session_key_for_route('group:111840729'),
                run_id='run-direct-1',
                timeout_ms=60_000,
            )
            assert route['route_key'] == 'group:111840729'
            assert qqma_session_routes.route_has_pending_run(scene='group', group_id='111840729') is True
            qqma_session_routes.complete_route_runs('group:111840729', ['run-direct-1'])
            assert qqma_session_routes.route_has_pending_run(scene='group', group_id='111840729') is False
        finally:
            qqma_session_routes.ROUTES_PATH = old_path


def test_history_delta_cursor_persists_and_resets_with_session():
    with tempfile.TemporaryDirectory() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            route = qqma_session_routes.upsert_route(
                scene='private', group_id='', user_id='10001', session_id='session-a',
            )
            assert route['history_delta_cursor'] == ''
            qqma_session_routes.update_route_cursor(
                route['route_key'], history_delta_cursor='cursor-a',
            )
            stored = qqma_session_routes.all_routes()[0]
            assert stored['history_delta_cursor'] == 'cursor-a'
            replaced = qqma_session_routes.replace_route_session(
                scene='private', group_id='', user_id='10001', session_id='session-b',
            )
            assert replaced['history_delta_cursor'] == ''
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._JSON_CACHE.clear()


def test_history_delta_cursor_update_rejects_replaced_session():
    with tempfile.TemporaryDirectory() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            route = qqma_session_routes.upsert_route(
                scene='private', group_id='', user_id='10001', session_id='session-new',
            )
            assert qqma_session_routes.update_route_cursor(
                route['route_key'],
                history_delta_cursor='old-session-cursor',
                expected_session_id='session-old',
            ) is False
            stored = qqma_session_routes.all_routes()[0]
            assert stored['session_id'] == 'session-new'
            assert stored['history_delta_cursor'] == ''
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._JSON_CACHE.clear()


def test_activate_route_polling_persists_once():
    with tempfile.TemporaryDirectory() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        old_write = qqma_session_routes._write_json
        writes: list[str] = []
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'

            def counted_write(path, data):
                writes.append(str(path))
                return old_write(path, data)

            qqma_session_routes._write_json = counted_write
            qqma_session_routes.activate_route_polling(
                scene='group', group_id='111840729', user_id='u1',
                session_id=session_key_for_route('group:111840729'), run_id='run-once',
            )
            assert writes == [str(qqma_session_routes.ROUTES_PATH)]
        finally:
            qqma_session_routes._write_json = old_write
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes._JSON_CACHE.clear()


def test_write_json_uses_unique_atomic_temp_files_under_parallel_writers():
    with tempfile.TemporaryDirectory() as td:
        path = Path(td) / 'routes.json'

        def write_one(idx: int) -> None:
            qqma_session_routes._write_json(path, {'idx': idx})

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write_one, range(40)))

        data = json.loads(path.read_text(encoding='utf-8'))
        assert isinstance(data.get('idx'), int)
        assert not list(path.parent.glob('*.tmp'))


def test_active_routes_does_not_delete_expired_observed_session_files():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old_routes = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = root / 'routes.json'
            route_key = 'group:111840729:observed_chat_deadbeef'
            qqma_session_routes.ROUTES_PATH.write_text(json.dumps({
                route_key: {
                    'route_key': route_key,
                    'scene': 'group',
                    'group_id': '111840729',
                    'user_id': '',
                    'lane': 'observed_chat_deadbeef',
                    'session_id': qqma_session_routes.session_key_for_route(route_key),
                    'qqma_poll_active': False,
                    'qqma_poll_state': 'idle',
                    'qqma_poll_until_ms': 0,
                    'qqma_observe_until_ms': 0,
                    'last_seen_timestamp_ms': 1,
                    'created_at': '2026-01-01T00:00:00Z',
                    'updated_at': '2026-01-01T00:00:00Z',
                },
            }), encoding='utf-8')

            assert qqma_session_routes.active_routes() == []
            routes = json.loads(qqma_session_routes.ROUTES_PATH.read_text(encoding='utf-8'))
            assert route_key in routes
        finally:
            qqma_session_routes.ROUTES_PATH = old_routes


def test_active_routes_does_not_rewrite_normalized_foreign_agent_routes():
    with tempfile.TemporaryDirectory() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        old_match = qqma_session_routes.session_key_matches_active_agent
        old_write = qqma_session_routes._write_json
        writes = []
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            qqma_session_routes.ROUTES_PATH.write_text(json.dumps({
                'private:legacy': {
                    'route_key': 'private:legacy',
                    'scene': 'private',
                    'user_id': 'legacy',
                    'session_id': 'agent:retired:qqbot:direct:legacy',
                    'qqma_poll_active': False,
                    'qqma_poll_state': 'idle',
                    'qqma_poll_until_ms': 0,
                    'qqma_observe_until_ms': 0,
                    'active_run_ids': [],
                    'qqma_typing_until_ms': 0,
                    'qqma_response_session_id': '',
                    'updated_at': '2026-01-01T00:00:00Z',
                },
            }), encoding='utf-8')
            qqma_session_routes.session_key_matches_active_agent = lambda _value: False
            qqma_session_routes._write_json = lambda *args, **kwargs: writes.append((args, kwargs))
            assert qqma_session_routes.active_routes() == []
            assert writes == []
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes.session_key_matches_active_agent = old_match
            qqma_session_routes._write_json = old_write
            qqma_session_routes._JSON_CACHE.clear()


def test_active_routes_does_not_rewrite_normalized_current_agent_idle_routes():
    with tempfile.TemporaryDirectory() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        old_match = qqma_session_routes.session_key_matches_active_agent
        old_write = qqma_session_routes._write_json
        writes = []
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            qqma_session_routes.ROUTES_PATH.write_text(json.dumps({
                'private:current': {
                    'route_key': 'private:current',
                    'scene': 'private',
                    'user_id': 'current',
                    'session_id': 'agent:qqmanageragent:qqbot:direct:current',
                    'qqma_poll_active': False,
                    'qqma_poll_state': 'idle',
                    'qqma_poll_until_ms': 0,
                    'qqma_observe_until_ms': 0,
                    'active_run_ids': [],
                    'qqma_typing_until_ms': 0,
                    'updated_at': '2026-01-01T00:00:00Z',
                },
            }), encoding='utf-8')
            qqma_session_routes.session_key_matches_active_agent = lambda _value: True
            qqma_session_routes._write_json = lambda *args, **kwargs: writes.append((args, kwargs))
            assert qqma_session_routes.active_routes() == []
            assert writes == []
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
            qqma_session_routes.session_key_matches_active_agent = old_match
            qqma_session_routes._write_json = old_write
            qqma_session_routes._JSON_CACHE.clear()


def test_cleanup_expired_observed_sessions_deletes_openclaw_session_files():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        old_routes = qqma_session_routes.ROUTES_PATH
        old_map = qqma_session_routes.SESSION_MAP_PATH
        old_session_dir = qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR
        try:
            qqma_session_routes.ROUTES_PATH = root / 'routes.json'
            qqma_session_routes.SESSION_MAP_PATH = root / 'openclaw_sessions.json'
            qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR = root / 'agent_sessions'
            qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR.mkdir(parents=True)
            route_key = 'group:111840729:observed_chat_deadbeef'
            session_key = qqma_session_routes.session_key_for_route(route_key)
            session_uuid = '11111111-2222-3333-4444-555555555555'
            old_ms = 1
            qqma_session_routes.ROUTES_PATH.write_text(json.dumps({
                route_key: {
                    'route_key': route_key,
                    'scene': 'group',
                    'group_id': '111840729',
                    'user_id': '',
                    'lane': 'observed_chat_deadbeef',
                    'session_id': session_key,
                    'qqma_poll_active': False,
                    'qqma_poll_state': 'idle',
                    'qqma_poll_until_ms': 0,
                    'qqma_observe_until_ms': 0,
                    'last_seen_timestamp_ms': old_ms,
                    'created_at': '2026-01-01T00:00:00Z',
                    'updated_at': '2026-01-01T00:00:00Z',
                },
                'group:111840729': {
                    'route_key': 'group:111840729',
                    'scene': 'group',
                    'group_id': '111840729',
                    'lane': '',
                    'session_id': 'agent:qqmanageragent:conv:durable',
                    'updated_at': '2026-01-01T00:00:00Z',
                },
            }), encoding='utf-8')
            qqma_session_routes.SESSION_MAP_PATH.write_text(json.dumps({
                route_key: {'session_key': session_key},
                'group:111840729': {'session_key': 'agent:qqmanageragent:conv:durable'},
            }), encoding='utf-8')
            session_file = qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR / f'{session_uuid}.jsonl'
            sidecar = qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR / f'{session_uuid}.trajectory.jsonl'
            checkpoint = qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR / f'{session_uuid}.checkpoint.abc.jsonl'
            durable_file = qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR / 'durable.jsonl'
            for path in (session_file, sidecar, checkpoint, durable_file):
                path.write_text('x', encoding='utf-8')
            (qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR / 'sessions.json').write_text(json.dumps({
                session_key: {'sessionId': session_uuid, 'sessionFile': str(session_file)},
                'agent:qqmanageragent:conv:durable': {'sessionId': 'durable', 'sessionFile': str(durable_file)},
            }), encoding='utf-8')

            released = []
            result = qqma_session_routes.cleanup_expired_observed_sessions(
                now_ms=2_000_000_000_000,
                release_session_listeners=lambda session_ids, _not_after_ms: (
                    released.extend(sorted(session_ids))
                    or {'ok': True, 'released': sorted(session_ids), 'not_subscribed': []}
                ),
            )
            assert released == [session_key]
            assert result == {
                'pruned_routes': 1,
                'pruned_sessions': 1,
                'release_blocked_sessions': 0,
                'listener_release_ok': True,
            }
            routes = json.loads(qqma_session_routes.ROUTES_PATH.read_text(encoding='utf-8'))
            session_map = json.loads(qqma_session_routes.SESSION_MAP_PATH.read_text(encoding='utf-8'))
            store = json.loads((qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR / 'sessions.json').read_text(encoding='utf-8'))
            assert route_key not in routes
            assert route_key not in session_map
            assert session_key not in store
            assert not session_file.exists()
            assert not sidecar.exists()
            assert not checkpoint.exists()
            assert durable_file.exists()
            assert 'group:111840729' in routes
            assert 'agent:qqmanageragent:conv:durable' in store
        finally:
            qqma_session_routes.ROUTES_PATH = old_routes
            qqma_session_routes.SESSION_MAP_PATH = old_map
            qqma_session_routes.OPENCLAW_AGENT_SESSION_DIR = old_session_dir


def test_all_routes_dedupes_legacy_observed_group_routes():
    with tempfile.TemporaryDirectory() as td:
        old_path = qqma_session_routes.ROUTES_PATH
        try:
            qqma_session_routes.ROUTES_PATH = Path(td) / 'routes.json'
            qqma_session_routes.ROUTES_PATH.write_text(json.dumps({
                'group:321734968:observed': {
                    'route_key': 'group:321734968:observed',
                    'scene': 'group',
                    'group_id': '321734968',
                    'user_id': '',
                    'lane': 'observed',
                    'session_id': session_key_for_route('group:321734968:observed'),
                    'updated_at': '2099-01-01T00:00:00Z',
                },
                'group:321734968': {
                    'route_key': 'group:321734968',
                    'scene': 'group',
                    'group_id': '321734968',
                    'user_id': '',
                    'lane': '',
                    'session_id': session_key_for_route('group:321734968'),
                    'updated_at': '2026-01-01T00:00:00Z',
                },
            }), encoding='utf-8')
            routes = all_routes()
        finally:
            qqma_session_routes.ROUTES_PATH = old_path
    assert len(routes) == 1
    assert routes[0]['route_key'] == 'group:321734968'
    assert routes[0]['lane'] == ''
    assert routes[0]['session_id'] == session_key_for_route('group:321734968')
