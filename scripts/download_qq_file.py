#!/usr/bin/env python3
"""Download a QQ file via Snowluma and make it accessible on the host filesystem.

Usage:
    python3 scripts/download_qq_file.py <file_id>
    python3 scripts/download_qq_file.py --list-dir <file_id>  # only show the target dir

Output (stdout JSON):
    {"ok": true, "local_path": "/path/to/file", "file_name": "name.pdf", "file_size": 123456}
    {"ok": false, "error": "..."}
"""

import json
import os
import subprocess
import sys
from pathlib import Path

# Add project root to path
PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client

# Where downloaded files land on the host
DOWNLOAD_DIR = Path('/home/leon/OpenClawWorkspaces/qq_downloads')

# Docker container name
CONTAINER_NAME = 'snowluma'


def _container_temp_dir() -> Path:
    """The temp dir inside the Snowluma container where get_file saves files."""
    return Path('/app/.config/QQ/Snowluma/temp')


def download_file(file_id: str) -> dict:
    file_id = str(file_id or '').strip()
    if not file_id:
        return {'ok': False, 'error': 'file_id is required'}

    # 1. Call Snowluma get_file API
    client = get_snowluma_client()
    res = client.get_file(file_id)
    if not res.get('ok'):
        body = res.get('body', {}) or {}
        msg = str(body.get('message') or body.get('wording') or 'snowluma_get_file_failed')
        return {'ok': False, 'error': msg}

    data = res.get('body', {}).get('data', {}) or {}
    container_path = str(data.get('file') or data.get('url') or '')
    file_name = str(data.get('file_name') or os.path.basename(container_path) or 'unknown')
    file_size = int(data.get('file_size') or 0)

    if not container_path:
        return {'ok': False, 'error': 'no file path in response'}

    # 2. Ensure download dir exists
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)

    # 3. Copy file from container to host (skip if already exists with matching size)
    local_path = DOWNLOAD_DIR / file_name

    if local_path.exists() and local_path.stat().st_size == file_size:
        # File already cached, skip download
        return {
            'ok': True,
            'local_path': str(local_path.resolve()),
            'file_name': file_name,
            'file_size': file_size,
            'cached': True,
        }

    try:
        # Use docker cp to copy from container
        result = subprocess.run(
            ['docker', 'cp', f'{CONTAINER_NAME}:{container_path}', str(local_path)],
            capture_output=True, text=True, timeout=15,
        )
        if result.returncode != 0:
            return {'ok': False, 'error': f'docker_cp_failed: {result.stderr.strip()[:300]}'}
    except FileNotFoundError:
        return {'ok': False, 'error': 'docker command not found'}
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': 'docker cp timed out'}
    except Exception as exc:
        return {'ok': False, 'error': f'docker_cp_exception: {str(exc)[:300]}'}

    # 4. Verify
    if not local_path.exists():
        return {'ok': False, 'error': 'file not found after docker cp'}

    actual_size = local_path.stat().st_size
    return {
        'ok': True,
        'local_path': str(local_path.resolve()),
        'file_name': file_name,
        'file_size': actual_size,
    }


def main():
    args = sys.argv[1:]
    if not args or args[0] in ('-h', '--help'):
        print('Usage: python3 scripts/download_qq_file.py <file_id>', file=sys.stderr)
        sys.exit(1)

    show_dir = False
    file_id = args[0]
    if file_id == '--list-dir':
        if len(args) < 2:
            print(json.dumps({'ok': False, 'error': 'file_id required after --list-dir'}))
            sys.exit(1)
        show_dir = True
        file_id = args[1]

    result = download_file(file_id)

    if show_dir:
        result['download_dir'] = str(DOWNLOAD_DIR)
        # Also list what's already downloaded
        try:
            result['existing_files'] = [f.name for f in sorted(DOWNLOAD_DIR.iterdir()) if f.is_file()]
        except Exception:
            result['existing_files'] = []

    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main()
