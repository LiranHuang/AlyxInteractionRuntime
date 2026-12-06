import io
import json
import sqlite3
import urllib.error
from pathlib import Path

import pytest
from jsonschema.exceptions import ValidationError

from alyx_interaction_runtime.native_owner import bridge as bridge_module
from alyx_interaction_runtime.native_owner import desktop as desktop_module
from alyx_interaction_runtime.native_owner.bridge import NativeBridge
from alyx_interaction_runtime.native_owner.contracts import NativeTaskSpec
from alyx_interaction_runtime.native_owner.store import NativeTaskConflict, NativeTaskStore


def _store(*task_ids: str) -> NativeTaskStore:
    store = NativeTaskStore(sqlite3.connect(":memory:"))
    for task_id in task_ids:
        store.enqueue(NativeTaskSpec(
            task_id=task_id,
            task_type="arsenal_catalog_update_dispatch",
            business_id=task_id,
            dispatch_id=task_id,
            payload={
                "task_type": "arsenal_catalog_update_dispatch",
                "run_id": task_id,
                "content": "execute commands only",
                "source_facts": [{"path": __file__}],
            },
        ))
    return store


@pytest.mark.parametrize('failure_stage', ['argument_defaults_and_dsh_discovery', 'credentials', 'active_run_check', 'build_dispatch'])
def test_windows_launcher_persists_redacted_initialization_failure(tmp_path, monkeypatch, failure_stage):
    from scripts import arsenal_catalog_update_scan as launcher
    monkeypatch.setattr(launcher, 'PROJECT_ROOT', tmp_path)
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher'])
    def fail():
        raise RuntimeError('private-account-password')
    monkeypatch.setattr(launcher, '_discover_dsh_url', fail if failure_stage == 'argument_defaults_and_dsh_discovery' else lambda: 'http://127.0.0.1')
    monkeypatch.setattr(launcher.runner, 'resolve_catalog_update_credentials', fail if failure_stage == 'credentials' else lambda: ('account', 'password'))
    monkeypatch.setattr(launcher.runner, 'active_run_id', fail if failure_stage == 'active_run_check' else lambda: '')
    if failure_stage == 'build_dispatch':
        monkeypatch.setattr(launcher.runner, 'build_dispatch', lambda **_kwargs: fail())
    with pytest.raises(RuntimeError):
        launcher._entrypoint()
    files = list((tmp_path / 'artifacts' / 'arsenal_catalog_launcher_failures').glob('*.json'))
    assert len(files) == 1
    raw = files[0].read_text(encoding='utf-8')
    data = json.loads(raw)
    assert data['stage'] == failure_stage and data['exception_class'] == 'RuntimeError'
    assert 'private-account-password' not in raw and 'password' not in raw
    assert data['frames']


def test_windows_launcher_refuses_existing_artifact_root(tmp_path, monkeypatch):
    from scripts import arsenal_catalog_update_scan as launcher
    root = tmp_path / 'existing'
    root.mkdir()
    evidence = root / 'evidence.txt'
    evidence.write_text('preserve', encoding='utf-8')
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher', '--run-id', 'existing'])
    monkeypatch.setenv('ALYX_WINDOWS_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(launcher.runner, 'resolve_catalog_update_credentials', lambda: ('account', 'password'))
    monkeypatch.setattr(launcher.runner, 'active_run_id', lambda: '')
    monkeypatch.setattr(launcher.runner, 'artifact_paths', lambda _run_id: {'task_root': root, 'dispatch': root / 'dispatch.json'})
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'acquire_run', lambda *_args, **_kwargs: pytest.fail('must not acquire'))
    monkeypatch.setattr(launcher, '_post', lambda *_args, **_kwargs: pytest.fail('must not contact DSH'))
    with pytest.raises(FileExistsError):
        launcher.main()
    assert evidence.read_text(encoding='utf-8') == 'preserve'


def test_windows_launcher_derives_shared_native_roots_from_instance_token() -> None:
    from scripts import arsenal_catalog_update_scan as launcher

    roots = launcher._native_root_defaults(Path(r'D:\AIRInstances\test-instance\secrets.env'))

    assert roots['ALYX_WINDOWS_RUNTIME_ROOT'] == str(launcher.PROJECT_ROOT)
    assert roots['ALYX_RUNTIME_ROOT'] == r'D:\AIRInstances\test-instance\runtime'
    assert roots['ALYX_STATE_ROOT'] == r'D:\AIRInstances\test-instance\state'
    assert roots['ALYX_ARTIFACT_ROOT'] == r'D:\AIRInstances\test-instance\artifacts'


def test_windows_launcher_retains_lease_after_ambiguous_post(tmp_path, monkeypatch):
    from scripts import arsenal_catalog_update_scan as launcher
    root = tmp_path / 'new'
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher', '--run-id', 'new'])
    monkeypatch.setenv('ALYX_WINDOWS_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(launcher.runner, 'resolve_catalog_update_credentials', lambda: ('account', 'password'))
    monkeypatch.setattr(launcher.runner, 'active_run_id', lambda: '')
    monkeypatch.setattr(launcher.runner, 'artifact_paths', lambda _run_id: {'task_root': root, 'dispatch': root / 'dispatch.json'})
    monkeypatch.setattr(launcher.runner, '_write_runtime_credentials', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.runner, 'set_active_run', lambda *_args: None)
    monkeypatch.setattr(launcher.runner, 'dispatch_message', lambda *_args: ('scan', None))
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'acquire_run', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'load_record', lambda *_args: {'state': 'TURN_RUNNING'})
    pending = []
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'mark_native_submission_pending', lambda run, session: pending.append((run, session)))
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'release_unsubmitted', lambda *_args, **_kwargs: pytest.fail('ambiguous submission released'))
    monkeypatch.setattr(launcher, '_token', lambda *_args: 'test-token')
    def post(_url, _token, body, timeout):
        assert body['contract'] == 'arsenal-direct-launch.v1'
        assert timeout is None
        raise TimeoutError('lost response')
    monkeypatch.setattr(launcher, '_post', post)
    with pytest.raises(TimeoutError, match='lost response'):
        launcher.main()
    assert (root / 'dispatch.json').exists()
    assert pending[0][0] == 'new' and pending[0][1].startswith('arsenal-')
    error = json.loads((root / 'launcher_error.json').read_text(encoding='utf-8'))
    assert error['stage'] == 'dsh_submission' and error['submission_started'] is True
    assert error['exception_class'] == 'TimeoutError' and 'lost response' not in str(error)


def test_windows_launcher_records_acquire_failure_without_releasing(tmp_path, monkeypatch):
    from scripts import arsenal_catalog_update_scan as launcher
    root = tmp_path / 'new'
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher', '--run-id', 'new'])
    monkeypatch.setattr(launcher.runner, 'resolve_catalog_update_credentials', lambda: ('account', 'password'))
    monkeypatch.setattr(launcher.runner, 'active_run_id', lambda: '')
    monkeypatch.setattr(launcher.runner, 'artifact_paths', lambda _run_id: {'task_root': root, 'dispatch': root / 'dispatch.json'})
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'acquire_run', lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError('private detail')))
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'load_record', lambda *_a: {})
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'release_unsubmitted', lambda *_a, **_k: pytest.fail('unowned lease released'))
    with pytest.raises(RuntimeError, match='private detail'):
        launcher.main()
    error = json.loads((root / 'launcher_error.json').read_text(encoding='utf-8'))
    assert error['stage'] == 'acquire_run' and error['submission_started'] is False
    assert 'private detail' not in str(error)


def test_windows_launcher_releases_connection_refused_before_acceptance(tmp_path, monkeypatch):
    from scripts import arsenal_catalog_update_scan as launcher
    root = tmp_path / 'new'
    monkeypatch.setattr(launcher.sys, 'argv', ['launcher', '--run-id', 'new'])
    monkeypatch.setenv('ALYX_WINDOWS_RUNTIME_ROOT', str(tmp_path))
    monkeypatch.setattr(launcher.runner, 'resolve_catalog_update_credentials', lambda: ('account', 'password'))
    monkeypatch.setattr(launcher.runner, 'active_run_id', lambda: '')
    monkeypatch.setattr(launcher.runner, 'artifact_paths', lambda _run_id: {'task_root': root, 'dispatch': root / 'dispatch.json'})
    monkeypatch.setattr(launcher.runner, '_write_runtime_credentials', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.runner, '_clear_runtime_credentials', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.runner, 'set_active_run', lambda *_args: None)
    monkeypatch.setattr(launcher.runner, 'dispatch_message', lambda *_args: ('scan', None))
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'acquire_run', lambda *_args, **_kwargs: None)
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'load_record', lambda *_args: {'state': 'TURN_RUNNING'})
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'mark_native_submission_pending', lambda *_args: None)
    released = []
    monkeypatch.setattr(launcher.arsenal_session_lifecycle, 'release_refused_native_submission_without_task', lambda *args, **kwargs: released.append((args, kwargs)))
    monkeypatch.setattr(launcher, '_token', lambda *_args: 'test-token')
    refusal = urllib.error.URLError(ConnectionRefusedError(10061, 'connection refused'))
    monkeypatch.setattr(launcher, '_post', lambda *_args: (_ for _ in ()).throw(refusal))
    with pytest.raises(urllib.error.URLError):
        launcher.main()
    assert released and released[0][0] == ('new',)
    assert released[0][1]['session_id'].startswith('arsenal-')


def test_windows_launcher_does_not_release_timeout_or_connection_reset():
    from scripts import arsenal_catalog_update_scan as launcher

    assert launcher._is_connection_refused_before_acceptance(
        urllib.error.URLError(ConnectionRefusedError(10061, 'connection refused')),
    ) is True
    assert launcher._is_connection_refused_before_acceptance(TimeoutError('timed out')) is False
    assert launcher._is_connection_refused_before_acceptance(
        urllib.error.URLError(ConnectionResetError(10054, 'connection reset')),
    ) is False


def test_windows_launcher_surfaces_bounded_dsh_http_error(monkeypatch):
    from scripts import arsenal_catalog_update_scan as launcher
    response = io.BytesIO(b'{"error":"direct_arsenal_non_success_terminal:none"}')
    failure = urllib.error.HTTPError(
        'http://127.0.0.1/internal/arsenal-catalog-launch', 500, 'error', {}, response,
    )
    monkeypatch.setattr(launcher.urllib.request, 'urlopen', lambda *_args, **_kwargs: (_ for _ in ()).throw(failure))
    with pytest.raises(RuntimeError, match=r'dsh_direct_launch_http_500:direct_arsenal_non_success_terminal:none'):
        launcher._post('http://127.0.0.1/internal/arsenal-catalog-launch', 'token', {'task_id': 'run'}, 10)


def test_windows_launcher_releases_only_terminal_turn_without_native_task():
    from scripts import arsenal_catalog_update_scan as launcher

    assert launcher._is_terminal_without_native_task({
        'accepted': False, 'terminal': True, 'terminal_state': 'NONE',
    }, submission_confirmed=False) is True
    assert launcher._is_terminal_without_native_task({
        'accepted': False, 'terminal': True, 'terminal_state': 'HELD_AMBIGUOUS',
    }, submission_confirmed=False) is False
    held = {
        'accepted': False, 'terminal': True, 'terminal_state': 'HELD_AMBIGUOUS',
        'failure': 'direct_arsenal_non_success_terminal:HELD_AMBIGUOUS',
    }
    assert launcher._is_terminal_without_native_task(held, submission_confirmed=False) is True
    assert launcher._is_terminal_without_native_task(held, submission_confirmed=True) is False
    assert launcher._is_terminal_without_native_task({
        'accepted': True, 'terminal': True, 'terminal_state': 'SUCCEEDED',
    }, submission_confirmed=True) is False


def test_native_catalog_schema_accepts_explicit_push_recording_page():
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS

    _VALIDATORS['arsenal_catalog_update_dispatch'].validate({
        'action': 'recording_product',
        'page_type': 'push_product_page',
        'product_title': '史无前例的优惠！',
        'remaining_delist_time': '23时58分',
        'reason': 'current pre-shop grid shows one USD push offer',
        'price_text': '$6.99',
        'recording_structure': 'single_product',
        'layout_evidence': {
            'visible_usd_options': [{'title': '史无前例的优惠！', 'price_text': '$6.99'}],
            'visible_family_controls': [],
        },
    })


def test_native_catalog_schema_exposes_initialize_as_the_only_pre_frame_action():
    from jsonschema import ValidationError
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS

    validator = _VALIDATORS['arsenal_catalog_update_dispatch']
    validator.validate({'action': 'initialize', 'reason': 'start fresh Windows scan'})
    with pytest.raises(ValidationError):
        validator.validate({
            'action': 'initialize',
            'page_type': 'loading_page',
            'reason': 'pre-frame action cannot claim a page',
        })


def test_native_catalog_schema_rejects_click_subject_and_retired_open_action():
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS

    validator = _VALIDATORS['arsenal_catalog_update_dispatch']
    click = {
        'action': 'coordinate_click',
        'page_type': 'shop_page',
        'grid_cell': 'R06C15:2',
        'reason': 'visible card is in this cell',
    }
    validator.validate(click)
    with pytest.raises(ValidationError):
        validator.validate({**click, 'click_subject': {
            'kind': 'product_card',
            'product_title': '黑箱子 x2',
            'price_text': '$1.99',
        }})
    with pytest.raises(ValidationError):
        validator.validate({
            'action': 'open_product_detail',
            'page_type': 'shop_page',
            'grid_cell': 'R06C15:2',
            'product_title': '黑箱子 x2',
            'price_text': '$1.99',
            'reason': 'retired action must fail closed',
        })


def test_native_catalog_schema_separates_selected_child_from_all_visible_family_identity():
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS

    validator = _VALIDATORS['arsenal_catalog_update_dispatch']
    members = [
        {'title': '黑箱子 x2', 'price_text': '$1.99', 'remaining_delist_time': ''},
        {'title': '黑箱子 x5', 'price_text': '$5.99', 'remaining_delist_time': ''},
    ]
    validator.validate({
        'action': 'recording_product',
        'page_type': 'product_detail_page',
        'product_title': '黑箱子 x2',
        'family_title': '黑箱子系列',
        'family_base_title': '黑箱子',
        'remaining_delist_time': '',
        'reason': 'selected x2 heading and two sibling quantity selectors are visible',
        'layout_evidence': {
            'visible_usd_options': [
                {'title': item['title'], 'price_text': item['price_text']} for item in members
            ],
            'visible_family_controls': [],
        },
        'price_text': '',
        'recording_structure': 'all_visible_family',
        'family_members': members,
    })
    with pytest.raises(ValidationError):
        validator.validate({
            'action': 'recording_product',
            'page_type': 'product_detail_page',
            'product_title': '黑箱子 x2',
            'remaining_delist_time': '',
            'reason': 'claims this is a family but selects the ordinary branch',
            'price_text': '$1.99',
            'recording_structure': 'single_product',
            'layout_evidence': {
                'visible_usd_options': [
                    {'title': '黑箱子 x2', 'price_text': '$1.99'},
                    {'title': '黑箱子 x5', 'price_text': '$5.99'},
                ],
                'visible_family_controls': [],
            },
        })


def test_native_catalog_schema_rejects_legacy_self_contradictory_family_payload():
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS

    validator = _VALIDATORS['arsenal_catalog_update_dispatch']
    with pytest.raises(ValidationError):
        validator.validate({
            'action': 'recording_product',
            'page_type': 'product_detail_page',
            'product_title': '黑箱子 x2',
            'labels': ['传奇'],
            'contents': ['黑箱子 x1', '金币 100-500'],
            'remaining_delist_time': '',
            'reason': '详情页有多个 USD 数量档，属于数量选项家族',
            'price_text': '$1.99',
            'is_family_product': False,
        })
    with pytest.raises(ValidationError):
        validator.validate({
            'action': 'recording_product',
            'page_type': 'product_detail_page',
            'product_title': '黑箱子 x2',
            'remaining_delist_time': '',
            'reason': 'legacy boolean must not compete with the structure discriminator',
            'price_text': '$1.99',
            'recording_structure': 'single_product',
            'is_family_product': False,
            'layout_evidence': {
                'visible_usd_options': [{'title': '黑箱子 x2', 'price_text': '$1.99'}],
                'visible_family_controls': [],
            },
        })


def test_native_action_schemas_allow_waiting_only_on_loading_frames():
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS

    for task_type in ('qqma_recharge_dispatch', 'arsenal_catalog_update_dispatch'):
        validator = _VALIDATORS[task_type]
        validator.validate({
            'action': 'waiting',
            'page_type': 'loading_page',
            'reason': 'current frame is visibly loading',
        })
        with pytest.raises(ValidationError):
            validator.validate({
                'action': 'waiting',
                'page_type': 'shop_page',
                'reason': 'actionable shop frame must not be deferred',
            })


def test_native_recharge_schema_rejects_unrecognized_terminal_status():
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS

    validator = _VALIDATORS['qqma_recharge_dispatch']
    validator.validate({
        'action': 'abort_with_report',
        'report': {'boundary': 'steam checkout closed without authorization'},
        'terminal_status': 'authorization_test_completed_no_purchase',
        'reason': 'target, USD price and final authorization control verified before safe close and logout',
    })
    with pytest.raises(ValidationError):
        validator.validate({
            'action': 'abort_with_report',
            'report': {'boundary': 'invented model state'},
            'terminal_status': 'no_purchase_validation_complete',
            'reason': 'backend cannot persist this invented terminal status',
        })


def test_claim_task_claims_exact_task_without_consuming_earlier_queue_item():
    store = _store("first", "target")
    claim = store.claim_task("target", "owner", now_ms=100, lease_ms=100)
    assert claim["task_id"] == "target"
    assert store.status("first")["state"] == "QUEUED"
    assert store.claim_task("missing", "owner", now_ms=100, lease_ms=100) is None


def test_pristine_queued_task_can_be_cancelled_without_claim_or_invocation():
    store = _store('queued')
    queued = store.status('queued')
    kwargs = dict(
        expected_task_type=queued['task_type'],
        expected_business_id=queued['business_id'],
        expected_dispatch_id=queued['dispatch_id'],
        expected_payload_sha256=queued['payload_sha256'],
        result={'ok': False, 'terminal': True, 'executed': False},
        evidence={'source': 'closed_dsh_turn'},
        now_ms=200,
    )
    receipt = store.cancel_queued('queued', **kwargs)
    assert receipt['terminal_state'] == 'CANCELLED'
    assert receipt['claim_epoch'] == 0
    assert store.cancel_queued('queued', **kwargs) == receipt
    status = store.status('queued')
    assert status['state'] == 'CANCELLED'
    assert status['claim_epoch'] == 0
    assert status['claim_owner'] == ''
    assert status['lease_expires_at_ms'] is None
    assert store.tool_invocations('queued', 0) == []
    assert store.claim_task('queued', 'owner', now_ms=201, lease_ms=100) is None


def test_queued_cancel_rejects_wrong_identity_or_any_invocation_history():
    store = _store('queued')
    queued = store.status('queued')
    kwargs = dict(
        expected_task_type=queued['task_type'],
        expected_business_id=queued['business_id'],
        expected_dispatch_id=queued['dispatch_id'],
        expected_payload_sha256=queued['payload_sha256'],
        result={'ok': False}, evidence={'source': 'closed_dsh_turn'}, now_ms=200,
    )
    with pytest.raises(NativeTaskConflict, match='identity_conflict'):
        store.cancel_queued('queued', **(kwargs | {'expected_dispatch_id': 'foreign'}))
    store.db.execute(
        """INSERT INTO native_tool_invocations(
           invocation_id,task_id,claim_epoch,tool_call_id,tool_name,arguments_sha256,arguments_json,
           state,created_at_ms,updated_at_ms) VALUES (?,?,?,?,?,?,?,'FAILED_NOT_EXECUTED',?,?)""",
        ('invocation', 'queued', 0, 'call', 'arsenal_catalog_action', 'sha', '{}', 100, 100),
    )
    store.db.commit()
    with pytest.raises(NativeTaskConflict, match='has_tool_invocation'):
        store.cancel_queued('queued', **kwargs)


def test_desktop_lane_blocks_other_task_while_running_or_ambiguous():
    store = _store('first', 'target')
    first = store.claim_task('first', 'owner', now_ms=100, lease_ms=20)
    store.start('first', 'owner', first['claim_epoch'], now_ms=101, lease_ms=20)
    assert store.claim_task('target', 'other', now_ms=102, lease_ms=20) is None
    assert store.claim_task('target', 'other', now_ms=122, lease_ms=20) is None
    assert store.status('first')['state'] == 'HELD_AMBIGUOUS'
    assert store.status('target')['state'] == 'QUEUED'


def test_preexisting_multiple_leases_cannot_start_in_parallel():
    store = _store('first', 'target')
    first = store.claim_task('first', 'owner', now_ms=100, lease_ms=100)
    store.db.execute("UPDATE native_tasks SET state='LEASED', claim_owner='other', claim_epoch=1, lease_expires_at_ms=200 WHERE task_id='target'")
    store.db.commit()
    with pytest.raises(NativeTaskConflict, match='lane_occupied'):
        store.start('first', 'owner', first['claim_epoch'], now_ms=101, lease_ms=100)
    assert store.status('first')['state'] == 'LEASED'


def test_desktop_lane_blocks_inconsistent_terminal_row():
    store = _store('first', 'target')
    store.claim_task('first', 'owner', now_ms=100, lease_ms=20)
    store.db.execute("UPDATE native_tasks SET state='CANCELLED' WHERE task_id='first'")
    store.db.commit()
    assert store.claim_task('target', 'other', now_ms=121, lease_ms=20) is None
    assert store.status('target')['state'] == 'QUEUED'


def test_bridge_open_can_atomically_intake_and_claim_exact_task():
    store = _store()
    bridge = NativeBridge(store, lease_ms=100_000)
    payload = {
        "task_type": "arsenal_catalog_update_dispatch",
        "run_id": "task-1",
        "content": "execute commands only",
        "source_facts": [{"path": __file__}],
    }
    opened = bridge.open("task-1", {
        "task_id": "task-1",
        "task_type": "arsenal_catalog_update_dispatch",
        "business_id": "task-1",
        "dispatch_id": "dispatch-1",
        "payload": payload,
    })
    assert opened["task_id"] == "task-1"
    assert opened["payload"] == payload
    assert store.status("task-1")["state"] == "RUNNING"


def test_bridge_cli_reads_large_task_payload_from_stdin(tmp_path, monkeypatch, capsys):
    task_id = "large-stdin-task"
    task = {
        "task_id": task_id,
        "task_type": "arsenal_catalog_update_dispatch",
        "business_id": task_id,
        "dispatch_id": "large-stdin-dispatch",
        "payload": {
            "task_type": "arsenal_catalog_update_dispatch",
            "run_id": task_id,
            "content": "x" * 40_000,
            "source_facts": [{"path": __file__}],
        },
    }
    monkeypatch.setattr(bridge_module.sys, "stdin", io.StringIO(json.dumps(task)))
    assert bridge_module.main([
        "--db", str(tmp_path / "native.sqlite3"),
        "--lease-ms", "100000",
        "open", "--task-id", task_id, "--task-stdin",
    ]) == 0
    opened = json.loads(capsys.readouterr().out)
    assert opened["task_id"] == task_id
    assert opened["state"] == "RUNNING"
    assert opened["payload"]["content"] == "x" * 40_000


def test_bridge_stdin_json_error_reports_structure_without_payload(monkeypatch):
    monkeypatch.setattr(
        bridge_module.sys,
        "stdin",
        io.StringIO('{"secret":"must-not-leak"'),
    )
    with pytest.raises(
        ValueError,
        match=r"task_invalid_json_at_\d+_chars_\d+",
    ) as caught:
        bridge_module._read_stdin_json("task")
    assert "must-not-leak" not in str(caught.value)


def test_bridge_action_receipt_distinguishes_unstarted_committed_and_unresolved(tmp_path, monkeypatch, capsys):
    path = str(tmp_path / "native.sqlite3")
    store = NativeTaskStore.open(path)
    bridge = NativeBridge(store)
    task_id = "catalog-receipt"
    opened = bridge.open(task_id, {
        "task_id": task_id, "task_type": "arsenal_catalog_update_dispatch",
        "business_id": task_id, "dispatch_id": task_id,
        "payload": {
            "task_type": "arsenal_catalog_update_dispatch", "run_id": task_id,
            "content": "scan", "source_facts": [{"path": __file__}],
        },
    })

    def receipt(call_id, epoch=opened["claim_epoch"]):
        assert bridge_module.main([
            "--db", path, "status", "--task-id", task_id,
            "--claim-epoch", str(epoch), "--action-id", call_id,
        ]) == 0
        return json.loads(capsys.readouterr().out)

    args = {"action": "waiting", "page_type": "loading_page", "reason": "observe"}
    handler_result = {"ok": True, "status": "observed"}
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda _: handler_result)
    assert receipt("missing") == {"state": "NOT_STARTED"}
    assert receipt("missing", opened["claim_epoch"] + 1) == {}
    bridge.action(opened["token"], "committed", args)
    assert receipt("committed") == {"state": "SUCCEEDED", "result": handler_result}

    def interrupted(_):
        raise RuntimeError("uncertain child outcome")

    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", interrupted)
    with pytest.raises(RuntimeError, match="uncertain child outcome"):
        bridge.action(opened["token"], "interrupted", args)
    assert receipt("interrupted") == {"state": "UNRESOLVED"}
    assert receipt("another") == {"state": "UNRESOLVED"}
    store.db.close()


@pytest.mark.parametrize('command, extra, payload_request', [
    ('action', ['--action-id', 'call-1'], {'token': 'secret-token', 'arguments': {}}),
    ('finish', ['--state', 'FAILED'], {'token': 'secret-token', 'result': {}}),
])
def test_bridge_rejects_mixed_stdin_and_argv_token(tmp_path, monkeypatch, capsys, command, extra, payload_request):
    monkeypatch.setattr(bridge_module.sys, 'stdin', io.StringIO(json.dumps(payload_request)))
    code = bridge_module.main([
        '--db', str(tmp_path / 'native.sqlite3'), command, *extra,
        '--token', 'secret-token', '--request-stdin',
    ])
    captured = capsys.readouterr()
    assert code == 2
    assert 'request_stdin_cannot_be_combined_with_token' in captured.err
    assert 'secret-token' not in captured.err + captured.out


def test_bridge_setup_failure_does_not_enter_running(monkeypatch):
    from plugins.arsenal import arsenal_session_lifecycle
    store = _store('task-1')
    store.db.execute("UPDATE native_tasks SET payload_json=json_set(payload_json, '$._catalog_lifecycle_managed', json('true')) WHERE task_id='task-1'")
    store.db.commit()
    bridge = NativeBridge(store, lease_ms=100_000)
    monkeypatch.setattr(arsenal_session_lifecycle, 'mark_native_owner_started', lambda *_args: (_ for _ in ()).throw(RuntimeError('setup failed')))
    with pytest.raises(RuntimeError, match='setup failed'):
        bridge.open('task-1')
    assert store.status('task-1')['state'] == 'LEASED'
    assert store.db.execute('select count(*) from native_tool_invocations').fetchone()[0] == 0


def test_bridge_token_binds_internal_owner_task_and_epoch(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    assert opened["token"]
    assert "owner" not in opened
    assert store.status("task-1")["claim_owner"].startswith("native-bridge:")
    assert store.db.execute("SELECT token_sha256 FROM native_bridge_sessions").fetchone()[0] != opened["token"]
    assert bridge.status(token=opened["token"])["task_id"] == "task-1"
    with pytest.raises(NativeTaskConflict, match="token_invalid"):
        bridge.status(token=opened["token"] + "tampered")
    store.db.execute("UPDATE native_tasks SET claim_epoch=claim_epoch+1 WHERE task_id='task-1'")
    store.db.commit()
    with pytest.raises(NativeTaskConflict, match="stale_or_invalid"):
        bridge.status(token=opened["token"])


def test_bridge_schema_validation_precedes_handler_and_durable_success_replays(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    calls = []
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda args: calls.append(dict(args)) or {"ok": True, "terminal": False})
    with pytest.raises(ValueError, match="schema_invalid"):
        bridge.action(opened["token"], "bad", {"action": "waiting", "reason": "observe", "extra": True})
    assert calls == []
    arguments = {"action": "waiting", "page_type": "loading_page", "reason": "observe"}
    assert bridge.action(opened["token"], "same-id", arguments) == {"ok": True, "terminal": False}
    assert bridge.action(opened["token"], "same-id", arguments) == {"ok": True, "terminal": False}
    assert calls == [arguments]


def test_bridge_schema_error_is_branch_specific_and_does_not_echo_payload(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    calls = []
    monkeypatch.setitem(
        bridge_module._HANDLERS,
        "arsenal_catalog_update_dispatch",
        lambda args: calls.append(dict(args)) or {"ok": True, "terminal": False},
    )
    secret_marker = "must-not-be-echoed-from-reason"
    with pytest.raises(ValueError) as caught:
        bridge.action(
            opened["token"],
            "bad",
            {
                "action": "waiting",
                "page_type": "loading_page",
                "reason": secret_marker,
                "unexpected": True,
            },
        )
    message = str(caught.value)
    assert message.startswith("native_action_schema_invalid:")
    assert "unexpected" in message
    assert secret_marker not in message
    assert calls == []


def test_bridge_accepts_fresh_catalog_initialize_without_page_evidence(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    arguments = {"action": "initialize", "reason": "initialize this fresh catalog run"}
    calls = []
    monkeypatch.setitem(
        bridge_module._HANDLERS,
        "arsenal_catalog_update_dispatch",
        lambda args: calls.append(dict(args)) or {"ok": True, "status": "initialized", "terminal": False},
    )
    assert bridge.action(opened["token"], "initialize", arguments)["status"] == "initialized"
    assert calls == [arguments]


def test_recharge_native_binds_exact_claimed_order_without_global_guess(monkeypatch):
    seen = []
    monkeypatch.setattr(desktop_module, 'run_recharge_tool_action', lambda action, payload: seen.append((action, payload)) or {'ok': True})
    with pytest.raises(RuntimeError, match='identity_mismatch'):
        desktop_module.run_recharge_native_action({'action': 'waiting', 'reason': 'observe'})
    assert seen == []
    result = desktop_module.run_recharge_native_action({
        'action': 'waiting', 'page_type': 'loading_page', 'reason': 'observe',
        '_native_task_id': 'qqma-recharge-order-a', '_native_business_id': 'order-a', '_native_order_id': 'order-a', '_native_operator_id': 'operator-a',
    })
    assert result['ok'] is True
    assert seen[0][1]['task_id'] == 'qqma-recharge-order-a'
    assert seen[0][1]['source_order_id'] == 'order-a'
    assert seen[0][1]['operator_user_id'] == 'operator-a'
    with pytest.raises(RuntimeError, match='identity_mismatch'):
        desktop_module.run_recharge_native_action({'action': 'waiting', '_native_task_id': 'task-a', '_native_business_id': 'order-b', '_native_order_id': 'order-a'})
    assert len(seen) == 1


@pytest.mark.skipif(__import__('os').name != 'nt', reason='native Windows bootstrap')
def test_recharge_initialize_starts_native_runner_once_and_returns_grid(tmp_path, monkeypatch):
    from plugins.arsenal import arsenal_orders, qqma_recharge_dispatcher, qqma_recharge_runner, qqma_recharge_runner_launcher
    from alyx_interaction_runtime.native_owner.bridge import _VALIDATORS
    _VALIDATORS['qqma_recharge_dispatch'].validate({'action': 'initialize', 'reason': 'start Windows runner'})
    task = 'qqma-recharge-order-a'
    dispatch = {'task_id': task, 'source_order_id': 'order-a'}
    monkeypatch.setattr(arsenal_orders, 'get_order', lambda _: {'order_id': 'order-a'})
    monkeypatch.setattr(arsenal_orders, '_is_validation_recharge_order', lambda _: True)
    monkeypatch.setattr(arsenal_orders, 'build_qqma_recharge_dispatch', lambda *a, **k: dispatch)
    monkeypatch.setattr(qqma_recharge_runner, 'artifact_paths', lambda _: {'event': tmp_path / (task + '_runner_event.json')})
    calls = []
    monkeypatch.setattr(qqma_recharge_runner_launcher, 'start_autonomous_login_runner', lambda *a, **k: calls.append(1) or {'started': True, 'pid': 42})
    captures = iter([({}, ''), ({'visual_grid': {'rows': 8, 'cols': 12}}, '')])
    monkeypatch.setattr(qqma_recharge_dispatcher, '_wait_for_main_control_initial_capture', lambda *_: next(captures))
    monkeypatch.setattr(qqma_recharge_dispatcher, '_main_control_initial_source_facts', lambda fact: [
        {'path': str(tmp_path / 'grid.png'), 'mimeType': 'image/png'},
    ] if fact else [])
    store = NativeTaskStore(sqlite3.connect(':memory:'))
    store.enqueue(NativeTaskSpec(task, 'qqma_recharge_dispatch', 'order-a', 'dispatch-a', {
        'task_type': 'qqma_recharge_dispatch', 'task_id': task, 'source_order_id': 'order-a',
        'operator_user_id': 'operator-a', 'native_initialize': True, 'content': 'initialize first',
    }))
    bridge = NativeBridge(store)
    opened = bridge.open(task)
    early = bridge.action(opened['token'], 'early-wait', {
        'action': 'waiting', 'page_type': 'loading_page', 'reason': 'no first frame yet',
    })
    assert early['required_action'] == 'initialize' and early['executed'] is False
    assert not store.unresolved_tool_invocations(task, opened['claim_epoch'])
    args = {'action': 'initialize', 'reason': 'start Windows runner'}
    first = bridge.action(opened['token'], 'initialize-first', args)
    assert first['status'] == 'recharge_initializing' and first['terminal'] is False
    assert first['required_action'] == 'initialize'
    early_action = bridge.action(opened['token'], 'still-waiting', {
        'action': 'waiting', 'page_type': 'loading_page', 'reason': 'runner has started but no image',
    })
    assert early_action['required_action'] == 'initialize' and early_action['executed'] is False
    second = bridge.action(opened['token'], 'initialize-again', args)
    assert second['status'] == 'initialized'
    assert len(calls) == 1
    assert second['_openclaw_tool_result_bridge']['images'][0]['path'].endswith('grid.png')
    assert not store.unresolved_tool_invocations(task, opened['claim_epoch'])


@pytest.mark.skipif(__import__('os').name != 'nt', reason='native Windows bootstrap')
@pytest.mark.parametrize('runner_status', ['runner_failed', 'login_failed_credentials_requested'])
def test_recharge_initialize_reports_recorded_startup_failure(tmp_path, monkeypatch, runner_status):
    from plugins.arsenal import qqma_recharge_login_worker, qqma_recharge_runner

    task = 'qqma-recharge-order-a'
    status_path = tmp_path / 'status.json'
    status_path.write_text(json.dumps({'source_order_id': 'order-a', 'status': runner_status}), encoding='utf-8')
    (tmp_path / f'{task}_native_bootstrap.json').write_text(json.dumps({
        'task_id': task, 'order_id': 'order-a', 'state': 'started', 'pid': 42,
    }), encoding='utf-8')
    monkeypatch.setattr(qqma_recharge_login_worker, '_artifact_paths', lambda _: {'status': status_path})
    monkeypatch.setattr(qqma_recharge_runner, 'artifact_paths', lambda _: {'event': tmp_path / 'event.json'})
    result = desktop_module.run_recharge_native_action({
        'action': 'initialize', '_native_task_id': task, '_native_business_id': 'order-a',
        '_native_order_id': 'order-a', '_native_operator_id': 'operator-a',
    })
    assert result == {'ok': False, 'action': 'initialize', 'terminal': True,
                      'status': 'recharge_initialization_failed', 'reason': runner_status}


def test_recharge_native_bootstrap_without_facts_requires_initialize(tmp_path, monkeypatch):
    from alyx_interaction_runtime.native_owner.enqueue import validate_payload_identity
    from plugins.arsenal import qqma_recharge_runner
    payload = {'task_type': 'qqma_recharge_dispatch', 'task_id': 'qqma-recharge-order-a',
               'source_order_id': 'order-a', 'content': 'initialize first', 'native_initialize': True}
    validate_payload_identity(payload, 'qqma_recharge_dispatch', 'qqma-recharge-order-a', 'order-a')
    with pytest.raises(ValueError, match='source_facts_required'):
        validate_payload_identity({**payload, 'native_initialize': False}, 'qqma_recharge_dispatch', 'qqma-recharge-order-a', 'order-a')
    monkeypatch.setattr(qqma_recharge_runner, 'artifact_paths', lambda _: {'event': tmp_path / 'event.json'})
    result = desktop_module.run_recharge_native_action({'action': 'waiting', '_native_task_id': 'qqma-recharge-order-a',
        '_native_business_id': 'order-a', '_native_order_id': 'order-a', '_native_operator_id': 'op',
        '_native_initialize_required': True})
    assert result['required_action'] == 'initialize'
    assert result['executed'] is False and result['terminal'] is False


def test_recharge_terminal_exposes_action_identity_for_native_fence(monkeypatch):
    monkeypatch.setattr(desktop_module, 'run_recharge_tool_action', lambda *a: {
        'ok': True, 'terminal': True, 'execution': {'action': 'logout_account', 'terminal': True}})
    result = desktop_module.run_recharge_native_action({
        'action': 'logout_account', '_native_task_id': 'qqma-recharge-order-a',
        '_native_business_id': 'order-a', '_native_order_id': 'order-a', '_native_operator_id': 'op'})
    assert result['action'] == 'logout_account' and result['terminal'] is True


def test_catalog_native_rejects_wrong_active_run_before_desktop_effect(monkeypatch):
    monkeypatch.setattr(desktop_module, "active_run_id", lambda: "other-run")
    touched = []
    monkeypatch.setattr(desktop_module, "_credentials_for_run", lambda _run_id: touched.append(True))
    with pytest.raises(RuntimeError, match="catalog_active_run_mismatch"):
        desktop_module.run_catalog_native_action({
            "action": "initialize", "reason": "start", "_native_task_id": "task-1",
            "_native_business_id": "task-1", "_native_run_id": "task-1",
        })
    assert touched == []


def test_catalog_native_requires_initialize_before_desktop_effect(monkeypatch, tmp_path):
    monkeypatch.setattr(desktop_module, "active_run_id", lambda: "task-1")
    monkeypatch.setattr(desktop_module, "artifact_paths", lambda _run_id: {
        "page_fact": tmp_path / "page_fact.json",
    })
    touched = []
    monkeypatch.setattr(desktop_module, "_credentials_for_run", lambda _run_id: touched.append(True))
    with pytest.raises(RuntimeError, match="catalog_initialize_required"):
        desktop_module.run_catalog_native_action({
            "action": "waiting", "page_type": "loading_page", "reason": "observe",
            "_native_task_id": "task-1", "_native_business_id": "task-1", "_native_run_id": "task-1",
        })
    assert touched == []


def test_catalog_initialize_reuses_committed_page_without_login(monkeypatch, tmp_path):
    page_fact = tmp_path / "page_fact.json"
    page_fact.write_text('{"page_type":"shop_page"}', encoding="utf-8")
    monkeypatch.setattr(desktop_module, "active_run_id", lambda: "task-1")
    monkeypatch.setattr(desktop_module, "artifact_paths", lambda _run_id: {"page_fact": page_fact})
    touched = []
    monkeypatch.setattr(desktop_module, "_credentials_for_run", lambda _run_id: touched.append("credentials"))
    monkeypatch.setattr(desktop_module, "_run_windows_login", lambda **_kwargs: touched.append("login"))
    monkeypatch.setattr(desktop_module, "bridge_for_capture", lambda capture, **_kwargs: {"page_type": capture["page_type"]})
    result = desktop_module.run_catalog_native_action({
        "action": "initialize", "reason": "resume", "_native_task_id": "task-1",
        "_native_business_id": "task-1", "_native_run_id": "task-1",
    })
    assert result["status"] == "initialized"
    assert result["_openclaw_tool_result_bridge"]["page_type"] == "shop_page"
    assert touched == []


def test_catalog_initialize_returns_terminal_login_diagnostic(monkeypatch, tmp_path):
    import hashlib
    from types import SimpleNamespace

    paths = {name: tmp_path / (name + '.json') for name in (
        'page_fact', 'dispatch', 'native_bootstrap_state', 'timing', 'login_agent_review',
    )}
    email = 'test@example.invalid'
    paths['dispatch'].write_text(json.dumps({'credential_resolution': {
        'login_account_sha256_16': hashlib.sha256(email.encode()).hexdigest()[:16],
    }}), encoding='utf-8')
    monkeypatch.setattr(desktop_module, 'active_run_id', lambda: 'task-1')
    monkeypatch.setattr(desktop_module, 'artifact_paths', lambda _run_id: paths)
    monkeypatch.setattr(desktop_module, '_credentials_for_run', lambda _run_id: (email, 'dummy', 'eu'))
    cleared = []
    monkeypatch.setattr(desktop_module, '_clear_runtime_credentials', cleared.append)

    def finish_login(**kwargs):
        assert kwargs['wait_login_exit_seconds'] == 180
        kwargs['timing_path'].write_text('{"submitted":true,"login_form_exited":false}', encoding='utf-8')
        return SimpleNamespace(returncode=1, stderr='should never be forwarded')

    monkeypatch.setattr(desktop_module, '_run_windows_login', finish_login)
    result = desktop_module.run_catalog_native_action({
        'action': 'initialize', '_native_task_id': 'task-1',
        '_native_business_id': 'task-1', '_native_run_id': 'task-1',
    })
    assert result['status'] == 'catalog_login_not_verified' and result['terminal'] is True
    assert result['login_submitted'] is True
    assert 'should never be forwarded' not in json.dumps(result)
    assert not paths['page_fact'].exists()
    assert cleared == ['task-1']


def test_failure_and_cancellation_hold_desktop_even_without_unresolved_action():
    for state in ('FAILED', 'CANCELLED'):
        store = _store('task-1')
        bridge = NativeBridge(store, lease_ms=100_000)
        opened = bridge.open('task-1')
        receipt = bridge.finish(opened['token'], state, {'reason': 'no logout proof'})
        assert receipt['terminal_state'] == 'HELD_AMBIGUOUS'
        assert store.claim('other', lease_ms=100_000) is None


def test_operator_hold_terminalizes_exact_live_claim_without_desktop_action(monkeypatch):
    store = _store('task-1')
    bridge = NativeBridge(store, lease_ms=100_000)
    bridge.open('task-1')
    live = store.status('task-1')
    monkeypatch.setitem(
        bridge_module._HANDLERS,
        'arsenal_catalog_update_dispatch',
        lambda _args: pytest.fail('operator hold must not invoke a desktop handler'),
    )
    kwargs = {
        'expected_claim_owner': live['claim_owner'],
        'expected_claim_epoch': live['claim_epoch'],
        'operator': 'operator-1',
        'reason': 'DSH token holder ended and no model or tool process remains',
        'quiescence_evidence': 'turn/end seq=242; exact task/session process count=0',
    }

    receipt = bridge.operator_hold('task-1', **kwargs)

    assert receipt['terminal_state'] == 'HELD_AMBIGUOUS'
    assert receipt['result']['status'] == 'operator_held_after_token_loss'
    assert receipt['evidence']['source'] == 'native_operator_hold'
    assert receipt['evidence']['operator'] == 'operator-1'
    held = store.status('task-1')
    assert held['state'] == 'HELD_AMBIGUOUS'
    assert held['claim_owner'] == ''
    assert held['lease_expires_at_ms'] is None
    assert bridge.operator_hold('task-1', **kwargs) == receipt
    with pytest.raises(NativeTaskConflict, match='terminal_receipt_conflict'):
        bridge.operator_hold('task-1', **(kwargs | {'reason': 'different'}))


def test_operator_hold_rejects_wrong_claim_and_recovers_expired_claim():
    store = _store('task-1')
    bridge = NativeBridge(store, lease_ms=100_000)
    bridge.open('task-1')
    live = store.status('task-1')
    kwargs = {
        'expected_claim_owner': live['claim_owner'],
        'expected_claim_epoch': live['claim_epoch'],
        'operator': 'operator-1',
        'reason': 'quiescent token holder',
        'quiescence_evidence': 'verified no process',
    }
    with pytest.raises(NativeTaskConflict, match='stale_or_invalid_native_task_claim'):
        bridge.operator_hold('task-1', **(kwargs | {'expected_claim_owner': 'wrong-owner'}))
    store.db.execute(
        "UPDATE native_tasks SET lease_expires_at_ms=0 WHERE task_id='task-1'",
    )
    store.db.commit()
    with pytest.raises(NativeTaskConflict, match='stale_or_invalid_native_task_claim'):
        bridge.operator_hold('task-1', **(kwargs | {'expected_claim_epoch': live['claim_epoch'] + 1}))
    receipt = bridge.operator_hold('task-1', **kwargs)
    assert receipt['terminal_state'] == 'HELD_AMBIGUOUS'
    assert store.status('task-1')['claim_owner'] == ''
    assert bridge.operator_hold('task-1', **kwargs) == receipt


def test_operator_finalize_success_uses_latest_durable_terminal_invocation(monkeypatch):
    store = _store('task-1')
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open('task-1')
    terminal = {'ok': True, 'terminal': True, 'action': 'logout_account'}
    monkeypatch.setitem(
        bridge_module._HANDLERS,
        'arsenal_catalog_update_dispatch',
        lambda _args: terminal,
    )
    monkeypatch.setattr(
        bridge_module,
        'terminal_evidence',
        lambda task_type, task_id, result: {
            'verified': task_type,
            'task_id': task_id,
            'same': result == terminal,
        },
    )
    bridge.action(
        opened['token'], 'logout',
        {'action': 'logout_account', 'page_type': 'garage_page', 'reason': 'complete'},
    )
    live = store.status('task-1')

    receipt = bridge.operator_finalize_success(
        'task-1',
        expected_claim_owner=live['claim_owner'],
        expected_claim_epoch=live['claim_epoch'],
        operator='master',
        reason='finish token lost after canonical business terminal',
        quiescence_evidence='DSH request ended; exact task/model/tool process count=0',
    )

    assert receipt['terminal_state'] == 'SUCCEEDED'
    assert receipt['result']['status'] == 'operator_finalized_success_after_token_loss'
    assert receipt['evidence']['source'] == 'native_operator_success_after_token_loss'
    assert receipt['evidence']['terminal_result'] == terminal
    assert receipt['evidence']['release']['same'] is True
    assert store.status('task-1')['claim_owner'] == ''


def test_operator_finalize_success_rejects_unresolved_or_missing_terminal_invocation(monkeypatch):
    store = _store('task-1')
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open('task-1')
    live = store.status('task-1')
    kwargs = {
        'expected_claim_owner': live['claim_owner'],
        'expected_claim_epoch': live['claim_epoch'],
        'operator': 'master',
        'reason': 'token lost',
        'quiescence_evidence': 'exact process count=0',
    }
    with pytest.raises(NativeTaskConflict, match='terminal_invocation_required'):
        bridge.operator_finalize_success('task-1', **kwargs)

    monkeypatch.setitem(
        bridge_module._HANDLERS,
        'arsenal_catalog_update_dispatch',
        lambda _args: (_ for _ in ()).throw(TimeoutError('unknown effect')),
    )
    with pytest.raises(TimeoutError):
        bridge.action(
            opened['token'], 'uncertain',
            {'action': 'waiting', 'page_type': 'loading_page', 'reason': 'transition'},
        )
    with pytest.raises(NativeTaskConflict, match='unresolved_tool_invocation'):
        bridge.operator_finalize_success('task-1', **kwargs)


def test_operator_release_exposes_only_sanitized_terminal_hold_receipt():
    store = _store('task-1')
    claimed = store.claim_task('task-1', 'lost-owner', now_ms=100, lease_ms=100_000)
    store.start('task-1', 'lost-owner', claimed['claim_epoch'], now_ms=101, lease_ms=100_000)
    store.terminal(
        'task-1', 'lost-owner', claimed['claim_epoch'], 'HELD_AMBIGUOUS',
        {'terminal': True, 'reason': 'model turn ended without a usable token'},
        {'source': 'test'}, now_ms=102,
    )
    bridge = NativeBridge(store, lease_ms=100_000)
    released = bridge.operator_release(
        'task-1', expected_claim_epoch=claimed['claim_epoch'], operator='master',
        reason='login page verified after the failed validation',
        quiescence_evidence='exact validator and runner process count is zero',
    )
    assert released == {
        'released': True,
        'task_id': 'task-1',
        'claim_epoch': claimed['claim_epoch'],
        'operator': 'master',
        'prior_state': 'HELD_AMBIGUOUS',
        'released_at_ms': released['released_at_ms'],
    }
    assert 'prior_task' not in released and 'prior_invocations' not in released
    durable = store.get_operator_release('task-1', claimed['claim_epoch'])
    assert durable['quiescence_evidence'] == 'exact validator and runner process count is zero'
    assert bridge.operator_release(
        'task-1', expected_claim_epoch=claimed['claim_epoch'], operator='master',
        reason='login page verified after the failed validation',
        quiescence_evidence='exact validator and runner process count is zero',
    ) == released
    with pytest.raises(NativeTaskConflict, match='terminal_identity_mismatch'):
        bridge.operator_release(
            'task-1', expected_claim_epoch=claimed['claim_epoch'] + 1, operator='master',
            reason='wrong epoch', quiescence_evidence='process count zero',
        )


def test_cancel_queued_recharge_keeps_exact_identity_and_terminal_receipt():
    store = NativeTaskStore(sqlite3.connect(':memory:'))
    task_id = 'qqma-recharge-order-1'
    store.enqueue(NativeTaskSpec(task_id=task_id, task_type='qqma_recharge_dispatch',
        business_id='order-1', dispatch_id='dispatch-1', payload={'test': 1}))
    bridge = NativeBridge(store)
    with pytest.raises(NativeTaskConflict, match='identity'):
        bridge.cancel_queued_recharge(task_id, 'wrong-order', 'master')
    receipt = bridge.cancel_queued_recharge(task_id, 'order-1', 'master')
    assert receipt['terminal_state'] == 'CANCELLED' and receipt['claim_epoch'] == 0
    assert bridge.cancel_queued_recharge(task_id, 'order-1', 'master') == receipt
    assert store.status(task_id)['state'] == 'CANCELLED'


def test_cancel_leased_prestart_recharge_fences_the_old_owner():
    store = NativeTaskStore(sqlite3.connect(':memory:'))
    task_id = 'qqma-recharge-order-1'
    store.enqueue(NativeTaskSpec(task_id=task_id, task_type='qqma_recharge_dispatch',
        business_id='order-1', dispatch_id='dispatch-1', payload={'test': 1}))
    claim = store.claim_task(task_id, 'old-owner')
    bridge = NativeBridge(store)
    receipt = bridge.cancel_queued_recharge(task_id, 'order-1', 'master')
    assert receipt['terminal_state'] == 'CANCELLED' and receipt['claim_epoch'] == claim['claim_epoch']
    assert bridge.cancel_queued_recharge(task_id, 'order-1', 'master') == receipt
    with pytest.raises(NativeTaskConflict):
        store.start(task_id, 'old-owner', claim['claim_epoch'])


@pytest.mark.parametrize('task_type', ['arsenal_catalog_update_dispatch', 'qqma_recharge_dispatch'])
@pytest.mark.parametrize('pending_action', [False, True])
def test_expired_quarantine_release_preserves_evidence_and_fences_old_owner(task_type, pending_action):
    store = NativeTaskStore(sqlite3.connect(':memory:'))
    for task_id in ('crashed', 'next'):
        store.enqueue(NativeTaskSpec(task_id=task_id, task_type=task_type,
            business_id=task_id, dispatch_id=task_id, payload={'test': task_id}), now_ms=1)
    claimed = store.claim_task('crashed', 'lost-owner', now_ms=10, lease_ms=100)
    epoch = claimed['claim_epoch']
    store.start('crashed', 'lost-owner', epoch, now_ms=11, lease_ms=100)
    if pending_action:
        store.begin_tool_invocation('crashed', 'lost-owner', epoch, 'call-1', 'desktop_action',
            {'action': 'coordinate_click'}, invocation_id='invocation-1', now_ms=12)
    assert store.claim_task('next', 'new-owner', now_ms=200, lease_ms=100) is None
    held = store.status('crashed')
    assert held['state'] == 'HELD_AMBIGUOUS' and held['terminal_receipt'] is None
    bridge = NativeBridge(store)
    recovery_status = bridge.status(task_id='crashed')
    assert recovery_status['unresolved_tool_invocations'] == (['invocation-1'] if pending_action else [])
    assert recovery_status['operator_released'] is False
    with pytest.raises(ValueError, match='identity_and_evidence'):
        bridge.operator_release('crashed', expected_claim_epoch=epoch, operator='master', reason='checked', quiescence_evidence='')
    with pytest.raises(NativeTaskConflict, match='terminal_identity_mismatch'):
        bridge.operator_release('crashed', expected_claim_epoch=epoch + 1, operator='master', reason='checked', quiescence_evidence='desktop idle')
    assert store.get_operator_release('crashed', epoch) is None
    args = dict(expected_claim_epoch=epoch, operator='master', reason='checked outcome', quiescence_evidence='old process stopped and desktop inspected')
    result = bridge.operator_release('crashed', **args)
    assert result['released'] and result['prior_state'] == 'HELD_AMBIGUOUS'
    assert bridge.status(task_id='crashed')['operator_released'] is True
    receipt = store.get_operator_release('crashed', epoch)
    assert receipt['prior_task']['terminal_receipt_json'] is None
    assert receipt['quiescence_evidence'] == args['quiescence_evidence']
    assert len(receipt['prior_invocations']) == int(pending_action)
    if pending_action:
        assert receipt['prior_invocations'][0]['state'] == 'STARTED'
        assert store.unresolved_tool_invocations('crashed', epoch)[0]['invocation_id'] == 'invocation-1'
    assert bridge.operator_release('crashed', **args) == result
    assert store.status('crashed')['state'] == 'HELD_AMBIGUOUS'
    assert store.claim_task('crashed', 'late-owner', now_ms=201, lease_ms=100) is None
    assert store.claim_task('next', 'new-owner', now_ms=201, lease_ms=100)['task_id'] == 'next'
    with pytest.raises(NativeTaskConflict):
        store.heartbeat('crashed', 'lost-owner', epoch, now_ms=202, lease_ms=100)


@pytest.mark.parametrize('task_type', ['arsenal_catalog_update_dispatch', 'qqma_recharge_dispatch'])
def test_expired_quarantine_release_via_cli(tmp_path, task_type):
    import subprocess
    import sys
    db_path = tmp_path / 'native.sqlite3'
    store = NativeTaskStore.open(str(db_path))
    store.enqueue(NativeTaskSpec(task_id='crashed', task_type=task_type, business_id='business',
        dispatch_id='dispatch', payload={'test': True}), now_ms=1)
    claim = store.claim_task('crashed', 'old-owner', now_ms=10, lease_ms=100)
    store.start('crashed', 'old-owner', claim['claim_epoch'], now_ms=11, lease_ms=100)
    store.begin_tool_invocation('crashed', 'old-owner', claim['claim_epoch'], 'call', 'desktop_action',
        {'action': 'coordinate_click'}, invocation_id='invocation', now_ms=12)
    assert store.claim_task('missing', 'new-owner', now_ms=200, lease_ms=100) is None
    store.db.close()
    proc = subprocess.run([sys.executable, '-m', 'alyx_interaction_runtime.native_owner.bridge', '--db', str(db_path),
        'operator-release', '--task-id', 'crashed', '--expected-claim-epoch', str(claim['claim_epoch']),
        '--operator', 'test-operator', '--reason', 'outcome inspected', '--quiescence-evidence', 'process stopped and desktop inspected'],
        capture_output=True, text=True, encoding='utf-8', check=True)
    assert json.loads(proc.stdout)['released'] is True
    reopened = NativeTaskStore.open_readonly(str(db_path))
    try:
        assert reopened.status('crashed')['state'] == 'HELD_AMBIGUOUS'
        receipt = reopened.get_operator_release('crashed', claim['claim_epoch'])
        assert receipt['prior_invocations'][0]['invocation_id'] == 'invocation'
        assert receipt['prior_invocations'][0]['state'] == 'STARTED'
    finally:
        reopened.db.close()


def test_session_archive_authorization_requires_exact_native_and_lifecycle_terminal(monkeypatch):
    store = _store('task-1')
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open('task-1')
    terminal = {'ok': True, 'terminal': True, 'action': 'logout_account'}
    monkeypatch.setitem(
        bridge_module._HANDLERS,
        'arsenal_catalog_update_dispatch',
        lambda _args: terminal,
    )
    monkeypatch.setattr(
        bridge_module,
        'terminal_evidence',
        lambda *_args: {'lifecycle_state': 'COMPLETE'},
    )
    bridge.action(
        opened['token'], 'logout',
        {'action': 'logout_account', 'page_type': 'garage_page', 'reason': 'complete'},
    )
    bridge.finish(opened['token'], 'SUCCEEDED', {'content': 'done'})
    monkeypatch.setattr(
        bridge_module.arsenal_session_lifecycle,
        'load_record',
        lambda _task_id: {
            'state': 'COMPLETE',
            'session_backend': 'windows_native_owner',
            'expected_session_id': 'arsenal-session-1',
            'turn': {'dsh_session_id': 'arsenal-session-1'},
        },
    )
    monkeypatch.setattr(
        bridge_module.arsenal_session_lifecycle,
        'load_lease',
        lambda: {'owner_run_id': '', 'released_at': 'now'},
    )

    evidence = bridge.authorize_session_archive('task-1', 'arsenal-session-1')

    assert evidence['authorized'] is True
    assert evidence['native_terminal_state'] == 'SUCCEEDED'
    assert evidence['lifecycle_state'] == 'COMPLETE'
    with pytest.raises(NativeTaskConflict, match='lifecycle_evidence_mismatch'):
        bridge.authorize_session_archive('task-1', 'different-session')


def test_operator_prestart_hold_requires_exact_leased_task_without_session_or_invocation():
    store = _store('task-1')
    bridge = NativeBridge(store, lease_ms=100_000)
    claim = store.claim_task('task-1', 'opening-owner', lease_ms=100_000)
    receipt = bridge.operator_hold_prestart(
        'task-1',
        expected_claim_owner='opening-owner',
        expected_claim_epoch=claim['claim_epoch'],
        operator='master',
        reason='bridge_open_failed_before_session',
        quiescence_evidence='DSH turn is terminal; no bridge session and no invocation exist',
    )
    assert receipt['terminal_state'] == 'HELD_AMBIGUOUS'
    assert store.status('task-1')['state'] == 'HELD_AMBIGUOUS'
    assert store.tool_invocations('task-1', claim['claim_epoch']) == []

    other = _store('task-2')
    other_bridge = NativeBridge(other, lease_ms=100_000)
    other_claim = other.claim_task('task-2', 'opening-owner', lease_ms=100_000)
    other.db.execute(
        'INSERT INTO native_bridge_sessions(token_sha256,session_id,task_id,claim_owner,claim_epoch,created_at_ms) VALUES(?,?,?,?,?,?)',
        ('digest', 'session', 'task-2', 'opening-owner', other_claim['claim_epoch'], 1),
    )
    other.db.commit()
    status = other.status('task-2')
    with pytest.raises(NativeTaskConflict, match='requires_no_session_or_invocation'):
        other_bridge.operator_hold_prestart(
            'task-2', expected_claim_owner=status['claim_owner'], expected_claim_epoch=status['claim_epoch'],
            operator='master', reason='must fail', quiescence_evidence='session exists',
        )
    assert status['state'] == 'LEASED'


def test_distinct_actions_and_terminal_cannot_overtake_inflight_action(tmp_path):
    path = str(tmp_path / 'lane.sqlite3')
    first = NativeTaskStore.open(path)
    second = NativeTaskStore.open(path)
    try:
        first.enqueue(NativeTaskSpec('task-1', 'arsenal_catalog_update_dispatch', 'task-1', 'task-1', {'run_id': 'task-1'}))
        first.claim_task('task-1', 'owner', now_ms=100, lease_ms=100)
        first.start('task-1', 'owner', 1, now_ms=101, lease_ms=100)
        first.begin_tool_invocation('task-1', 'owner', 1, 'call-a', 'desktop_action', {}, invocation_id='a', now_ms=102)
        with pytest.raises(NativeTaskConflict, match='action_unresolved'):
            second.begin_tool_invocation('task-1', 'owner', 1, 'call-b', 'desktop_action', {}, invocation_id='b', now_ms=103)
        for state in ('SUCCEEDED', 'FAILED', 'CANCELLED'):
            with pytest.raises(NativeTaskConflict, match='unresolved_tool'):
                second.terminal('task-1', 'owner', 1, state, {}, {}, now_ms=104)
        assert second.status('task-1')['state'] == 'RUNNING'
    finally:
        first.db.close()
        second.db.close()


def test_bridge_unknown_effect_is_not_replayed_and_finish_is_held(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    arguments = {"action": "waiting", "page_type": "loading_page", "reason": "observe"}
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda _args: (_ for _ in ()).throw(TimeoutError("uncertain")))
    with pytest.raises(TimeoutError):
        bridge.action(opened["token"], "uncertain-id", arguments)
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda _args: {"ok": True})
    with pytest.raises(NativeTaskConflict, match="native_desktop_action_unresolved"):
        bridge.action(opened["token"], "uncertain-id", arguments)
    receipt = bridge.finish(opened["token"], "FAILED", {"reason": "effect uncertain"})
    assert receipt["terminal_state"] == "HELD_AMBIGUOUS"
    assert receipt["evidence"]["unresolved_tool_invocations"]
    assert store.claim("other", lease_ms=100_000) is None


def test_terminal_rejects_newer_action_after_evidence_snapshot(tmp_path):
    store = NativeTaskStore.open(str(tmp_path / 'race.sqlite3'))
    try:
        store.enqueue(NativeTaskSpec('task-1', 'arsenal_catalog_update_dispatch', 'task-1', 'task-1', {}))
        store.claim_task('task-1', 'owner', now_ms=100, lease_ms=100)
        store.start('task-1', 'owner', 1, now_ms=101, lease_ms=100)
        for call, invocation in [('first', 'z'), ('second', 'a')]:
            store.begin_tool_invocation('task-1', 'owner', 1, call, 'desktop_action', {}, invocation_id=invocation, now_ms=102)
            store.finish_tool_invocation(invocation, 'SUCCEEDED', result={'ok': True}, now_ms=102)
        with pytest.raises(NativeTaskConflict, match='terminal_invocation_changed'):
            store.terminal('task-1', 'owner', 1, 'SUCCEEDED', {}, {}, now_ms=103, expected_terminal_invocation_id='z')
        assert store.status('task-1')['state'] == 'RUNNING'
        assert store.terminal('task-1', 'owner', 1, 'SUCCEEDED', {}, {}, now_ms=103, expected_terminal_invocation_id='a')['terminal_state'] == 'SUCCEEDED'
    finally:
        store.db.close()


def test_bridge_success_uses_canonical_terminal_evidence(monkeypatch):
    store = _store("task-1")
    bridge = NativeBridge(store, lease_ms=100_000)
    opened = bridge.open("task-1")
    terminal = {"ok": True, "terminal": True, "action": "logout_account"}
    monkeypatch.setitem(bridge_module._HANDLERS, "arsenal_catalog_update_dispatch", lambda _args: terminal)
    monkeypatch.setattr(bridge_module, "terminal_evidence", lambda task_type, task_id, result: {"verified": task_type, "task_id": task_id, "same": result == terminal})
    arguments = {"action": "logout_account", "page_type": "shop_page", "reason": "complete"}
    assert bridge.action(opened["token"], "logout", arguments) == terminal
    receipt = bridge.finish(opened["token"], "SUCCEEDED", {"content": "done"})
    assert receipt["terminal_state"] == "SUCCEEDED"
    assert receipt["evidence"]["terminal_result"] == terminal
    assert receipt["evidence"]["release"]["same"] is True
