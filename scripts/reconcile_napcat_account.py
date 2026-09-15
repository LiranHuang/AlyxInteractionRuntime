#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
import yaml


ROOT = Path(__file__).resolve().parents[1]
NAPCAT_CONFIG = Path(
    os.getenv('QQAGENT_NAPCAT_CONFIG_PATH')
    or ROOT / 'config' / 'adapters' / 'napcat.yaml'
).expanduser().resolve()
STATE_PATH = ROOT / 'qq_agent_service' / 'state' / 'napcat_active_account.json'
CONTAINER = 'napcat'
CONTAINER_CONFIG_DIR = '/app/napcat/config'
POLL_SECONDS = 2.0
SNOWLUMA_POLL_SECONDS = 30.0
WEBUI_CREDENTIAL_TTL_SECONDS = 45 * 60
CONFIG_RECHECK_SECONDS = 60.0
_LAST_CONFIG_ACCOUNT = ''
_LAST_CONFIG_CHECK_AT = 0.0


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec='seconds')


def _run(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, check=check, text=True, capture_output=True)


def _docker_exec(script: str, *, check: bool = True) -> str:
    result = _run('docker', 'exec', CONTAINER, 'sh', '-lc', script, check=check)
    return result.stdout.strip()


def _load_cfg() -> dict[str, Any]:
    data = yaml.safe_load(NAPCAT_CONFIG.read_text(encoding='utf-8')) or {}
    napcat = data.get('napcat') if isinstance(data.get('napcat'), dict) else {}
    return napcat


def _runtime() -> str:
    return str(_load_cfg().get('runtime') or 'napcat').strip().lower()


def _snowluma_cfg() -> dict[str, Any]:
    cfg = _load_cfg()
    snowluma = cfg.get('snowluma') if isinstance(cfg.get('snowluma'), dict) else {}
    return {
        'webui_base': str(snowluma.get('webui_base') or cfg.get('webui_base') or 'http://127.0.0.1:6099/api').rstrip('/'),
        'onebot_base': str(snowluma.get('onebot_base') or 'http://127.0.0.1:3001').rstrip('/'),
        'account_id': str(snowluma.get('account_id') or '').strip(),
        'access_token': str(snowluma.get('access_token') or '').strip(),
    }


def _canonical_onebot_config() -> dict[str, Any]:
    cfg = _load_cfg()
    auth = cfg.get('auth') if isinstance(cfg.get('auth'), dict) else {}
    token = str(auth.get('token') or '')
    webhook_url = f'http://host.docker.internal:18910/api/v1/webhooks/napcat?token={token}'
    return {
        'network': {
            'httpServers': [{
                'enable': True,
                'name': 'qqagent-canonical',
                'host': '0.0.0.0',
                'port': 3001,
                'enableCors': True,
                'enableWebsocket': False,
                'messagePostFormat': 'array',
                'token': token,
                'debug': False,
            }],
            'httpSseServers': [],
            'httpClients': [{
                'enable': True,
                'name': 'qqagent-webhook',
                'url': webhook_url,
                'reportSelfMessage': False,
                'messagePostFormat': 'array',
                'token': token,
                'debug': False,
            }],
            'websocketServers': [],
            'websocketClients': [],
            'plugins': [],
        },
        'musicSignUrl': '',
        'enableLocalFile2Url': False,
        'parseMultMsg': False,
    }


def _read_state() -> dict[str, Any]:
    try:
        value = json.loads(STATE_PATH.read_text(encoding='utf-8')) if STATE_PATH.exists() else {}
    except Exception:
        value = {}
    return value if isinstance(value, dict) else {}


def _write_state(**updates: Any) -> dict[str, Any]:
    current = _read_state()
    current.update(updates)
    current['updated_at'] = _now()
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix('.tmp')
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.chmod(0o600)
    tmp.replace(STATE_PATH)
    return current


def _webui_base() -> str:
    cfg = _load_cfg()
    if _runtime() == 'snowluma':
        return _snowluma_cfg()['webui_base']
    return str(cfg.get('webui_base') or 'http://127.0.0.1:6099/api').rstrip('/')


def _snowluma_action(action: str, payload: dict[str, Any], timeout: float = 10) -> dict[str, Any]:
    cfg = _snowluma_cfg()
    headers = {'Content-Type': 'application/json'}
    if cfg['access_token']:
        headers['Authorization'] = f"Bearer {cfg['access_token']}"
    response = httpx.post(
        f"{cfg['onebot_base']}/{str(action).lstrip('/')}",
        json=dict(payload or {}),
        headers=headers,
        timeout=timeout,
        trust_env=False,
    )
    body = response.json() if response.text else {}
    if response.status_code != 200 or not isinstance(body, dict):
        raise RuntimeError(f'snowluma_action_failed:{action}:http_{response.status_code}')
    return body


def reconcile_snowluma_once() -> dict[str, Any]:
    cfg = _snowluma_cfg()
    login = _snowluma_action('get_login_info', {}, 5)
    login_data = login.get('data') if isinstance(login.get('data'), dict) else {}
    account_id = str(login_data.get('user_id') or cfg['account_id'] or '').strip()
    nickname = str(login_data.get('nickname') or login_data.get('nick') or '').strip()
    status = _snowluma_action('get_status', {}, 5)
    status_data = status.get('data') if isinstance(status.get('data'), dict) else {}
    online = bool(status_data.get('online')) or str(status.get('status') or '').lower() == 'ok'
    if not account_id.isdigit() or not online:
        return _write_state(
            api_ready=False,
            reconcile_status='snowluma_login_account_unresolved',
            webui_base=cfg['webui_base'],
            webui_credential='',
            webui_credential_expires_at=0,
        )
    previous = _read_state()
    generation = int(previous.get('generation') or 0)
    if str(previous.get('active_self_id') or '') != account_id:
        generation += 1
    ready = bool(status_data.get('online')) and bool(status_data.get('good', True))
    updates = {
        'active_self_id': account_id,
        'nickname': nickname,
        'generation': generation,
        'api_ready': ready,
        'webui_base': cfg['webui_base'],
        'webui_credential': '',
        'webui_credential_expires_at': 0,
        'webhook_expected': ready,
        'reconcile_status': 'ready' if ready else 'snowluma_probe_failed',
        'onebot_config_changed': False,
        'runtime': 'snowluma',
        'error': '',
    }
    was_ready = bool(previous.get('api_ready')) and str(previous.get('active_self_id') or '') == account_id
    if ready and not was_ready:
        now_epoch = time.time()
        updates['ready_since_at'] = _now()
        updates['ready_since_epoch'] = now_epoch
    elif ready:
        for key in ('ready_since_at', 'ready_since_epoch'):
            if key in previous:
                updates[key] = previous.get(key)
    return _write_state(**updates)


def _webui_credential() -> tuple[str, float]:
    state = _read_state()
    credential = str(state.get('webui_credential') or '').strip()
    expires_at = float(state.get('webui_credential_expires_at') or 0)
    if credential and expires_at > time.time() + 60:
        return credential, expires_at
    raw = _docker_exec("cat /app/napcat/config/webui.json", check=True)
    token = str((json.loads(raw) if raw else {}).get('token') or '')
    if not token:
        raise RuntimeError('napcat_webui_token_missing')
    digest = hashlib.sha256(f'{token}.napcat'.encode('utf-8')).hexdigest()
    response = httpx.post(
        f'{_webui_base()}/auth/login',
        json={'hash': digest},
        timeout=5,
        trust_env=False,
    )
    body = response.json() if response.text else {}
    data = body.get('data') if isinstance(body, dict) and isinstance(body.get('data'), dict) else {}
    credential = str(data.get('Credential') or '').strip()
    if response.status_code != 200 or not credential:
        raise RuntimeError('napcat_webui_auth_failed')
    return credential, time.time() + WEBUI_CREDENTIAL_TTL_SECONDS


def _webui_post(path: str, payload: dict[str, Any], credential: str) -> dict[str, Any]:
    response = httpx.post(
        f'{_webui_base()}{path}',
        json=payload,
        headers={'Authorization': f'Bearer {credential}', 'Content-Type': 'application/json'},
        timeout=10,
        trust_env=False,
    )
    body = response.json() if response.text else {}
    if response.status_code != 200 or not isinstance(body, dict) or int(body.get('code') or 0) != 0:
        raise RuntimeError(f'napcat_webui_call_failed:{path}')
    data = body.get('data')
    return data if isinstance(data, dict) else {}


def _probe_login_info(credential: str) -> tuple[str, str, bool]:
    data = _webui_post('/QQLogin/GetQQLoginInfo', {}, credential)
    return str(data.get('uin') or '').strip(), str(data.get('nick') or '').strip(), bool(data.get('online'))


def _read_account_config(account_id: str) -> dict[str, Any]:
    path = f'{CONTAINER_CONFIG_DIR}/onebot11_{account_id}.json'
    raw = _docker_exec(f"test -f '{path}' && cat '{path}' || true", check=False)
    try:
        value = json.loads(raw) if raw else {}
    except Exception:
        value = {}
    return value if isinstance(value, dict) else {}


def _sync_config_file(container_path: str, payload: dict[str, Any]) -> None:
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', suffix='.json', delete=False) as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write('\n')
        local_path = handle.name
    try:
        staged = f'{container_path}.qqagent.tmp'
        _run('docker', 'cp', local_path, f'{CONTAINER}:{staged}')
        _docker_exec(f"chmod 600 '{staged}' && mv '{staged}' '{container_path}'")
    finally:
        Path(local_path).unlink(missing_ok=True)


def _reconcile_account(account_id: str, credential: str) -> bool:
    global _LAST_CONFIG_ACCOUNT, _LAST_CONFIG_CHECK_AT
    now = time.time()
    if account_id == _LAST_CONFIG_ACCOUNT and now - _LAST_CONFIG_CHECK_AT < CONFIG_RECHECK_SECONDS:
        return False
    _LAST_CONFIG_ACCOUNT = account_id
    _LAST_CONFIG_CHECK_AT = now
    canonical = _canonical_onebot_config()
    current = _read_account_config(account_id)
    merged = dict(current)
    merged.update({key: value for key, value in canonical.items() if key != 'network'})
    merged['network'] = canonical['network']
    changed = current != merged
    if changed:
        _write_state(active_self_id=account_id, api_ready=False, reconcile_status='configuring')
        _sync_config_file(f'{CONTAINER_CONFIG_DIR}/onebot11_{account_id}.json', merged)
        _webui_post('/OB11Config/SetConfig', {'config': json.dumps(merged, ensure_ascii=False)}, credential)
    generic_raw = _docker_exec(f"test -f '{CONTAINER_CONFIG_DIR}/onebot11.json' && cat '{CONTAINER_CONFIG_DIR}/onebot11.json' || true", check=False)
    try:
        generic = json.loads(generic_raw) if generic_raw else {}
    except Exception:
        generic = {}
    if generic != canonical:
        _sync_config_file(f'{CONTAINER_CONFIG_DIR}/onebot11.json', canonical)
    return changed


def reconcile_once() -> dict[str, Any]:
    if _runtime() == 'snowluma':
        return reconcile_snowluma_once()
    credential, credential_expires_at = _webui_credential()
    account_id, nickname, online = _probe_login_info(credential)
    if not account_id.isdigit() or not online:
        return _write_state(
            api_ready=False,
            reconcile_status='login_account_unresolved',
            webui_base=_webui_base(),
            webui_credential=credential,
            webui_credential_expires_at=credential_expires_at,
        )
    previous = _read_state()
    generation = int(previous.get('generation') or 0)
    if str(previous.get('active_self_id') or '') != account_id:
        generation += 1
    if str(previous.get('active_self_id') or '') != account_id:
        _write_state(active_self_id=account_id, generation=generation, api_ready=False, reconcile_status='account_changed')
    changed = _reconcile_account(account_id, credential)
    status = _webui_post('/Debug/call', {'action': 'get_status', 'params': {}}, credential)
    status_data = status.get('data') if isinstance(status.get('data'), dict) else {}
    probed_id, nickname, online = _probe_login_info(credential)
    ready = probed_id == account_id and online and bool(status_data.get('online')) and bool(status_data.get('good'))
    updates = {
        'active_self_id': account_id,
        'nickname': nickname,
        'generation': generation,
        'api_ready': ready,
        'webui_base': _webui_base(),
        'webui_credential': credential,
        'webui_credential_expires_at': credential_expires_at,
        'webhook_expected': ready,
        'reconcile_status': 'ready' if ready else 'webui_probe_failed',
        'onebot_config_changed': changed,
        'error': '',
    }
    was_ready = bool(previous.get('api_ready')) and str(previous.get('active_self_id') or '') == account_id
    if ready and not was_ready:
        now_epoch = time.time()
        updates['ready_since_at'] = _now()
        updates['ready_since_epoch'] = now_epoch
    elif ready:
        for key in ('ready_since_at', 'ready_since_epoch'):
            if key in previous:
                updates[key] = previous.get(key)
    return _write_state(**updates)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument('--watch', action='store_true')
    parser.add_argument('--interval', type=float, default=None)
    args = parser.parse_args()
    if not args.watch:
        state = reconcile_once()
        print(json.dumps({key: value for key, value in state.items() if key != 'webui_credential'}, ensure_ascii=False))
        return 0
    poll_seconds = float(args.interval) if args.interval is not None else (SNOWLUMA_POLL_SECONDS if _runtime() == 'snowluma' else POLL_SECONDS)
    last_summary = ''
    while True:
        try:
            state = reconcile_once()
            summary = json.dumps({
                'active_self_id': state.get('active_self_id'),
                'generation': state.get('generation'),
                'api_ready': state.get('api_ready'),
                'reconcile_status': state.get('reconcile_status'),
            }, ensure_ascii=False, sort_keys=True)
            if summary != last_summary:
                print(summary, flush=True)
                last_summary = summary
        except Exception as exc:
            updates: dict[str, Any] = {
                'api_ready': False,
                'reconcile_status': 'reconcile_error',
                'error': f'{exc.__class__.__name__}: {exc}',
            }
            if 'napcat_webui_call_failed' in str(exc) or 'napcat_webui_auth_failed' in str(exc):
                updates['webui_credential'] = ''
                updates['webui_credential_expires_at'] = 0
            _write_state(**updates)
            print(f'reconcile_error: {exc.__class__.__name__}: {exc}', flush=True)
        time.sleep(max(1.0, poll_seconds))


if __name__ == '__main__':
    raise SystemExit(main())
