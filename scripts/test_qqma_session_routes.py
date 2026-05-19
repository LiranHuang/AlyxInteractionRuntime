import json
import tempfile
from pathlib import Path

from qq_agent_service.app import qqma_session_routes
from qq_agent_service.app.qqma_session_routes import all_routes, route_key_for, session_key_for_route


def test_group_route_shared_by_group_id():
    assert route_key_for('group', '469117293', '111') == 'group:469117293'
    assert route_key_for('group', '469117293', '222') == 'group:469117293'
    assert session_key_for_route('group:469117293') == session_key_for_route('group:469117293')


def test_private_route_by_user_id():
    assert route_key_for('private', '', '111') == 'private:111'
    assert route_key_for('private', '', '222') == 'private:222'
    assert session_key_for_route('private:111') != session_key_for_route('private:222')


def test_observed_group_route_uses_bound_group_session():
    normal = route_key_for('group', '469117293', '111')
    observed = route_key_for('group', '469117293', '111', 'observed')
    assert normal == 'group:469117293'
    assert observed == 'group:469117293'
    assert session_key_for_route(normal) == session_key_for_route(observed)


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
