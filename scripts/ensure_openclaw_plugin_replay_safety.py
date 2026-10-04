#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ReplaySafetyCompatibility:
    candidate_glob: str
    old_implementation: str
    fixed_implementation: str


OLD_IMPLEMENTATION = '''function isAgentToolReplaySafe(tool, options) {
\tif (options?.declaredReplaySafe?.(tool) === false) return false;
\treturn UNCONDITIONALLY_REPLAY_SAFE_TOOL_NAMES.has(normalizeToolName(tool.name ?? ""));
}'''
FIXED_IMPLEMENTATION = '''function isAgentToolReplaySafe(tool, options) {
\tconst declaredReplaySafe = options?.declaredReplaySafe?.(tool);
\tif (declaredReplaySafe !== void 0) return declaredReplaySafe;
\treturn UNCONDITIONALLY_REPLAY_SAFE_TOOL_NAMES.has(normalizeToolName(tool.name ?? ""));
}'''

POLICY_OLD_IMPLEMENTATION = '''function isAgentToolReplaySafe(tool, options) {
\tif (options?.declaredReplaySafe?.(tool) === false) return false;
\treturn UNCONDITIONALLY_REPLAY_SAFE_TOOL_NAMES.has(normalizeToolPolicyName(tool.name ?? ""));
}'''
POLICY_FIXED_IMPLEMENTATION = '''function isAgentToolReplaySafe(tool, options) {
\tconst declaredReplaySafe = options?.declaredReplaySafe?.(tool);
\tif (declaredReplaySafe !== void 0) return declaredReplaySafe;
\treturn UNCONDITIONALLY_REPLAY_SAFE_TOOL_NAMES.has(normalizeToolPolicyName(tool.name ?? ""));
}'''


SUPPORTED_COMPATIBILITY: dict[str, ReplaySafetyCompatibility] = {
    '2026.7.1-2': ReplaySafetyCompatibility(
        candidate_glob='attempt.tool-run-context-*.js',
        old_implementation=OLD_IMPLEMENTATION,
        fixed_implementation=FIXED_IMPLEMENTATION,
    ),
    '2026.9.6': ReplaySafetyCompatibility(
        candidate_glob='tool-replay-safety-*.mjs',
        old_implementation=POLICY_OLD_IMPLEMENTATION,
        fixed_implementation=POLICY_FIXED_IMPLEMENTATION,
    ),
}


def ensure_plugin_replay_safety(package_dir: Path) -> dict[str, str | bool]:
    package_dir = package_dir.resolve()
    package = json.loads((package_dir / 'package.json').read_text(encoding='utf-8'))
    version = str(package.get('version') or '')
    compatibility = SUPPORTED_COMPATIBILITY.get(version)
    if compatibility is None:
        raise RuntimeError(f'unsupported_openclaw_replay_classifier_version_{version}')

    candidates = sorted((package_dir / 'dist').glob(compatibility.candidate_glob))
    if len(candidates) != 1:
        raise RuntimeError(f'expected_one_openclaw_replay_classifier_found_{len(candidates)}')
    target = candidates[0]
    source = target.read_text(encoding='utf-8')
    if compatibility.fixed_implementation in source:
        return {'ok': True, 'changed': False, 'version': version, 'path': str(target)}
    if compatibility.old_implementation not in source:
        raise RuntimeError('openclaw_replay_classifier_signature_changed')
    backup = target.with_name(f'{target.name}.qqma-replay-safety.backup')
    if not backup.exists():
        shutil.copy2(target, backup)
    patched = source.replace(
        compatibility.old_implementation,
        compatibility.fixed_implementation,
        1,
    )
    if patched.count(compatibility.fixed_implementation) != 1:
        raise RuntimeError('openclaw_replay_classifier_patch_not_unique')
    fd, temporary_name = tempfile.mkstemp(prefix=f'.{target.name}.', suffix='.tmp', dir=target.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8', newline='') as handle:
            handle.write(patched)
        os.replace(temporary_name, target)
    finally:
        try:
            Path(temporary_name).unlink()
        except FileNotFoundError:
            pass
    return {
        'ok': True,
        'changed': True,
        'version': version,
        'path': str(target),
        'backup': str(backup),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--package-dir', required=True)
    args = parser.parse_args()
    result = ensure_plugin_replay_safety(Path(args.package_dir))
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
