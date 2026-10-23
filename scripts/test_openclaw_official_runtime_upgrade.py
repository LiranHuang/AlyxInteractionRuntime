"""Compatibility boundaries for reviewed official OpenClaw upgrades."""
import json
from pathlib import Path

from scripts import ensure_openclaw_managed_flow_context_compaction as context
from scripts import ensure_openclaw_session_identity_snapshot as identity


def test_98_identity_projection_is_exact_and_idempotent(tmp_path):
    (tmp_path / 'dist').mkdir()
    (tmp_path / 'package.json').write_text(json.dumps({'version': '2026.9.8'}))
    target = tmp_path / 'dist' / 'sessions-read-candidate.mjs'
    target.write_text(identity.ANCHOR.removeprefix('\t'))
    assert identity.ensure_session_identity_snapshot(tmp_path)['changed'] is True
    assert identity.ensure_session_identity_snapshot(tmp_path)['changed'] is False
    for field in ('lifecycleRevision', 'activeWriterRunId', 'hasActiveRun', 'activeRunIds'):
        assert field in target.read_text()


def test_98_keeps_managed_grid_context_transform(tmp_path):
    (tmp_path / 'dist').mkdir()
    (tmp_path / 'package.json').write_text(json.dumps({'version': '2026.9.8'}))
    target = tmp_path / 'dist' / 'builtin-openclaw-candidate.mjs'
    target.write_text(context.ANCHOR + context.OLD_TRANSFORM)
    assert context.ensure_managed_flow_context_compaction(tmp_path)['changed'] is True
    assert context.ensure_managed_flow_context_compaction(tmp_path)['changed'] is False
    assert context.COMPACTOR in target.read_text()
    assert context.FIXED_TRANSFORM in target.read_text()


def test_2026105_keeps_managed_grid_context_transform(tmp_path):
    (tmp_path / 'dist').mkdir()
    (tmp_path / 'package.json').write_text(json.dumps({'version': '2026.10.5'}))
    target = tmp_path / 'dist' / 'attempt-system-prompt-prepare-candidate.mjs'
    target.write_text(context.ANCHOR + context.OLD_TRANSFORM_2026105)
    assert context.ensure_managed_flow_context_compaction(tmp_path)['changed'] is True
    assert context.ensure_managed_flow_context_compaction(tmp_path)['changed'] is False
    patched = target.read_text()
    assert context.COMPACTOR in patched
    assert context.FIXED_TRANSFORM_2026105 in patched
    assert 'const modelContext = compactQqmaManagedFlowContext(rawModelContext, attempt.sessionKey);' in patched


def test_2026105_deploy_uses_only_remaining_context_adapter():
    root = Path(__file__).resolve().parents[1]
    deployment = (root / 'scripts/sync_qqma_recharge_plugin_runtime.sh').read_text()
    assert 'ensure_openclaw_agent_validation_handoff.py' not in deployment
    assert 'ensure_openclaw_plugin_replay_safety.py' not in deployment
    assert '2026.10.5' in deployment
    assert 'ensure_openclaw_managed_flow_context_compaction.py' in deployment
    assert 'ensure_openclaw_session_identity_snapshot.py' not in deployment
    metadata = json.loads((root / 'plugins/qqma-recharge-action/openclaw.plugin.json').read_text())['toolMetadata']
    assert set(metadata) == {'qqma_recharge_action', 'arsenal_catalog_action'}
    assert all(item['replaySafe'] is False for item in metadata.values())
