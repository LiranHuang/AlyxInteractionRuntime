from qq_agent_service.app.qqma_session_routes import route_key_for, session_key_for_route


def test_group_route_shared_by_group_id():
    assert route_key_for('group', '469117293', '111') == 'group:469117293'
    assert route_key_for('group', '469117293', '222') == 'group:469117293'
    assert session_key_for_route('group:469117293') == session_key_for_route('group:469117293')


def test_private_route_by_user_id():
    assert route_key_for('private', '', '111') == 'private:111'
    assert route_key_for('private', '', '222') == 'private:222'
    assert session_key_for_route('private:111') != session_key_for_route('private:222')


def test_observed_group_route_uses_separate_lane():
    normal = route_key_for('group', '469117293', '111')
    observed = route_key_for('group', '469117293', '111', 'observed')
    assert normal == 'group:469117293'
    assert observed == 'group:469117293:observed'
    assert session_key_for_route(normal) != session_key_for_route(observed)
