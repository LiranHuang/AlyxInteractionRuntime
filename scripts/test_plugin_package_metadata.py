#!/usr/bin/env python3
"""Guard the package descriptors for every configured AIR plugin."""
from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'alyx_interaction_runtime' / 'config' / 'plugins.yaml'


def main() -> None:
    raw = yaml.safe_load(CONFIG_PATH.read_text(encoding='utf-8')) or {}
    entries = raw.get('plugins') if isinstance(raw, dict) else None
    assert isinstance(entries, list) and entries
    names = [str(entry.get('name') or '') for entry in entries if isinstance(entry, dict)]
    assert len(names) == len(entries)
    assert len(names) == len(set(names))
    for entry in entries:
        assert isinstance(entry, dict)
        name = str(entry['name'])
        package = ROOT / 'plugins' / name
        descriptor = package / 'plugin.yaml'
        implementation = package / 'plugin.py'
        assert implementation.is_file(), f'missing plugin implementation: {name}'
        assert descriptor.is_file(), f'missing package descriptor: {name}'
        local = yaml.safe_load(descriptor.read_text(encoding='utf-8')) or {}
        assert isinstance(local, dict), f'invalid package descriptor: {name}'
        for key in ('name', 'module', 'factory'):
            assert local.get(key) == entry.get(key), f'package descriptor {key} mismatch: {name}'
    print(f'OK: {len(entries)} configured plugins have matching package metadata')


if __name__ == '__main__':
    main()
