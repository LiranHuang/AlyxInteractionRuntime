from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
import tempfile

import yaml

FILES = ('alyx-runtime.runtime-config.yaml', 'plugins.yaml', 'alyx-runtime.bridge.yaml')
RETIRED = ('persistent_backend', 'qqma_session_mirror', 'openclaw_fallback', 'direct_model', 'generic_api')
STATE = '/var/lib/alyx/state'
QR_OLD = 'AlyxInteractionRuntime/alyx_interaction_runtime/static/join/main_group_111840729_qr.jpg'
QR_NEW = '/opt/alyx/alyx_interaction_runtime/static/join/main_group_111840729_qr.jpg'


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def atomic_write(path: Path, data: bytes, mode: int = 0o600) -> None:
    fd, name = tempfile.mkstemp(prefix='.migration-', dir=path.parent)
    try:
        os.chmod(name, mode)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def mapping(value, label):
    if not isinstance(value, dict):
        raise ValueError(f'invalid {label}')
    return value


def state_dir(value):
    if not isinstance(value, str):
        raise ValueError('invalid state_dir')
    value = value.replace('\\', '/')
    if PureWindowsPath(value).is_absolute() or PureWindowsPath(value).drive or PurePosixPath(value).is_absolute():
        raise ValueError('absolute state_dir')
    parts = PurePosixPath(value).parts
    if '..' in parts:
        raise ValueError('escaping state_dir')
    for prefix in (('qq_agent_service', 'state'), ('AlyxInteractionRuntime', 'qq_agent_service', 'state'), ('alyx_interaction_runtime', 'state')):
        if parts[:len(prefix)] == prefix:
            parts = parts[len(prefix):]
            break
    return '/'.join(parts)


def transform(runtime, plugins, bridge, agent):
    runtime = mapping(runtime, 'runtime config')
    plugins = mapping(plugins, 'plugin config')
    bridge = mapping(bridge, 'bridge config')
    for key in RETIRED:
        runtime.pop(key, None)
    runtime['safe_root'] = ''
    runtime['state_files'] = {}
    mapping(runtime.setdefault('agent_runtime', {}), 'agent_runtime')['active_agent_id'] = agent
    runtime['model_backend'] = {'mode': 'air_mcp'}
    runtime['external_dependencies'] = {agent: {
        'project_root': f'{STATE}/agents/{agent}/workspace',
        'memory_root': f'{STATE}/agents/{agent}/workspace/memory',
        'knowledge_root': f'{STATE}/agents/{agent}/workspace/memory/knowledge_base',
        'memory_knowledge_root': f'{STATE}/agents/{agent}/workspace/memory/knowledge_base',
        'wotb_state_root': f'{STATE}/plugins/wotb',
        'arsenal_knowledge_root': f'{STATE}/plugins/arsenal/knowledge_base',
        'weekly_report_context_root': f'{STATE}/plugins/weekly_legion_report/group_memory',
    }}
    welcome = mapping(runtime.get('join_welcome', {}), 'join_welcome')
    groups = mapping(welcome.get('group_templates', {}), 'group_templates')
    for group in groups.values():
        group = mapping(group, 'group_template')
        if group.get('qr_image_path') == QR_OLD:
            group['qr_image_path'] = QR_NEW
    wotb = mapping(runtime.get('wotb', {}), 'wotb')
    wotb.pop('worker_url', None)
    rows = plugins.get('plugins')
    if not isinstance(rows, list):
        raise ValueError('invalid plugins')
    for row in rows:
        row = mapping(row, 'plugin')
        if 'state_dir' in row:
            row['state_dir'] = state_dir(row['state_dir'])
    for section, field in (('audit', 'jsonl_path'), ('routing', 'routes_file')):
        if section in bridge:
            mapping(bridge[section], section).pop(field, None)
    return runtime, plugins, bridge


def migrate(root: Path, agent: str):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*', agent):
        raise ValueError('invalid active agent id')
    if root.is_symlink() or not root.is_dir():
        raise ValueError('invalid instance root')
    runtime_root = root / 'runtime'
    if runtime_root.is_symlink() or not runtime_root.is_dir():
        raise ValueError('invalid runtime root')
    paths = [runtime_root / name for name in FILES]
    if any(path.is_symlink() or not path.is_file() for path in paths):
        raise ValueError('missing or unsafe configuration file')
    originals = [path.read_bytes() for path in paths]
    documents = [yaml.safe_load(data) for data in originals]
    transformed = transform(*documents, agent)
    outputs = [yaml.safe_dump(doc, allow_unicode=True, sort_keys=False).encode('utf-8') for doc in transformed]
    # A second invocation must not rewrite bytes or create a new receipt.
    if all(yaml.safe_load(before) == after for before, after in zip(originals, transformed)):
        return False
    backup_root = root / 'migration-backups'
    if backup_root.is_symlink() or (backup_root.exists() and not backup_root.is_dir()):
        raise ValueError('unsafe backup root')
    backup_root.mkdir(mode=0o700, exist_ok=True)
    identity = digest(json.dumps([digest(x) for x in originals], separators=(',', ':')).encode())
    backup = backup_root / identity
    if backup.is_symlink() or (backup.exists() and not backup.is_dir()):
        raise ValueError('unsafe backup')
    backup.mkdir(mode=0o700, exist_ok=True)
    for name, data in zip(FILES, originals):
        target = backup / name
        if target.is_symlink() or (target.exists() and target.read_bytes() != data):
            raise ValueError('backup collision')
        if not target.exists():
            atomic_write(target, data)
    receipt = {'version': 1, 'files': {name: {'before_sha256': digest(before), 'after_sha256': digest(after)} for name, before, after in zip(FILES, originals, outputs)}}
    receipt_path = backup / 'receipt.json'
    if receipt_path.is_symlink() or (receipt_path.exists() and json.loads(receipt_path.read_text(encoding='utf-8')) != receipt):
        raise ValueError('receipt collision')
    # Complete backup and receipt before replacing any live configuration.
    atomic_write(receipt_path, (json.dumps(receipt, indent=2) + '\n').encode())
    if any(path.read_bytes() != before for path, before in zip(paths, originals)):
        raise ValueError('configuration changed during migration')
    try:
        for path, output in zip(paths, outputs):
            atomic_write(path, output, path.stat().st_mode & 0o777)
    except Exception:
        for path, before in zip(paths, originals):
            atomic_write(path, before, path.stat().st_mode & 0o777)
        raise
    return True


def main():
    parser = argparse.ArgumentParser(description='Migrate one stopped AIR instance configuration')
    parser.add_argument('--instance-root', required=True, type=Path)
    parser.add_argument('--active-agent-id', required=True)
    args = parser.parse_args()
    try:
        changed = migrate(args.instance_root, args.active_agent_id)
    except (ValueError, OSError, yaml.YAMLError):
        parser.exit(1, 'migration failed; inspect input and backup permissions\n')
    print('migration complete' if changed else 'already migrated')


if __name__ == '__main__':
    main()
