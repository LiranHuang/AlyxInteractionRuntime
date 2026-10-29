from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import yaml
from qq_agent_service.app.snowluma_account_runtime import read_snowluma_account_state
from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from qq_agent_service.app.config_service import get_snowluma_adapter_config_path

QQAGENT_ROOT = Path(__file__).resolve().parents[2]
SNOWLUMA_CFG_PATH = get_snowluma_adapter_config_path()
DEFAULT_TIMEOUT_SECONDS = 12
MEDIA_SEGMENT_TIMEOUT_SECONDS = 120
MEDIA_SEGMENT_TYPES = {'image', 'record', 'file', 'video'}
PACKET_SENDER_RECOVERY_DELAY_SECONDS = 12


def _segments_timeout(segments: list[dict[str, Any]]) -> int:
    for segment in list(segments or []):
        if not isinstance(segment, dict):
            continue
        if str(segment.get('type') or '').strip().lower() in MEDIA_SEGMENT_TYPES:
            return MEDIA_SEGMENT_TIMEOUT_SECONDS
    return DEFAULT_TIMEOUT_SECONDS


class SnowlumaClientService:
    def __init__(self) -> None:
        cfg = yaml.safe_load(SNOWLUMA_CFG_PATH.read_text(encoding='utf-8')) or {}
        nap = cfg.get('snowluma', {}) if isinstance(cfg, dict) else {}
        self.runtime = str(nap.get('runtime') or '').strip().lower()
        self.webui_base = str(nap.get('webui_base', 'http://127.0.0.1:6099/api')).rstrip('/')
        snowluma = nap.get('snowluma') if isinstance(nap.get('snowluma'), dict) else {}
        accounts = nap.get('accounts') if isinstance(nap.get('accounts'), dict) else {}
        default_account = accounts.get('default') if isinstance(accounts.get('default'), dict) else {}
        auth = nap.get('auth') if isinstance(nap.get('auth'), dict) else {}
        self.snowluma_webui_base = str(snowluma.get('webui_base') or self.webui_base).rstrip('/')
        self.snowluma_onebot_base = str(
            snowluma.get('onebot_base')
            or default_account.get('api_base')
            or nap.get('api_base')
            or 'http://127.0.0.1:3001'
        ).rstrip('/')
        self.snowluma_account_id = str(snowluma.get('account_id') or default_account.get('self_id') or '').strip()
        self.snowluma_access_token = str(
            os.environ.get('ALYX_SNOWLUMA_TOKEN')
            or snowluma.get('access_token')
            or default_account.get('token')
            or auth.get('token')
            or ''
        ).strip()
        self._background_poll_lock = threading.Lock()

    def _effective_runtime(self) -> str:
        # Snowluma is the sole supported OneBot runtime.  The state file is
        # still consulted for account generation, but it must not select a
        # retired transport implementation.
        return 'snowluma'

    def effective_runtime(self) -> str:
        """Return the OneBot runtime that will handle the next API call."""
        return self._effective_runtime()

    def _snowluma_call(self, action: str, payload: dict[str, Any], timeout: int) -> tuple[int, dict[str, Any]]:
        headers = {'Content-Type': 'application/json'}
        if self.snowluma_access_token:
            headers['Authorization'] = f'Bearer {self.snowluma_access_token}'
        response = httpx.post(
            f'{self.snowluma_onebot_base}/{str(action).lstrip("/")}',
            json=dict(payload or {}),
            headers=headers,
            timeout=timeout,
            trust_env=False,
        )
        raw = response.json() if response.text else {}
        return response.status_code, raw if isinstance(raw, dict) else {}

    def _debug_call(self, action: str, payload: dict[str, Any], timeout: int) -> tuple[int, dict[str, Any]]:
        """Compatibility seam for callers that instrument OneBot requests.

        It intentionally has no runtime selection or WebUI fallback: every
        request is issued through the canonical Snowluma OneBot endpoint.
        """
        return self._snowluma_call(action, payload, timeout)

    def is_success(self, response_json: dict[str, Any] | None, http_status: int) -> bool:
        body = response_json if isinstance(response_json, dict) else {}
        if int(http_status or 0) < 200 or int(http_status or 0) >= 300:
            return False
        if body.get('error') not in (None, '', {}):
            return False
        retcode = body.get('retcode', None)
        if retcode is not None:
            try:
                return int(retcode) == 0
            except Exception:
                return False
        status = str(body.get('status', '') or '').strip().lower()
        if status in {'ok', 'success'}:
            return True
        if status in {'failed', 'error'}:
            return False
        msg = f"{body.get('message', '')} {body.get('wording', '')}".lower()
        if any(x in msg for x in ['failed', 'error', 'not found', 'invalid', 'forbidden', '失败', '拒绝']):
            return False
        return True

    def _generation_gate(self, expected_generation: int | None = None) -> tuple[bool, str, dict[str, Any]]:
        """Guard only explicitly generation-bound outbound requests.

        OneBot actions are already bound to the configured Snowluma/Snowluma
        endpoint. ``get_login_info`` is diagnostic metadata, not an action
        prerequisite; a failed probe must never suppress a moderation request.
        """
        state = read_snowluma_account_state()
        if expected_generation is None:
            return True, '', state
        if int(state.get('generation') or 0) != int(expected_generation):
            return False, 'snowluma_account_generation_mismatch', state
        return True, '', state

    def call_api(
        self,
        action: str,
        payload: dict[str, Any],
        timeout: int = DEFAULT_TIMEOUT_SECONDS,
        *,
        expected_generation: int | None = None,
    ) -> dict[str, Any]:
        path = f"/{str(action).lstrip('/')}"
        transport = self.effective_runtime()
        generation_ok, generation_error, account_state = self._generation_gate(expected_generation)
        if not generation_ok:
            audit(
                'snowluma_api_call_skipped_generation_mismatch',
                action=path,
                transport=transport,
                error=generation_error,
                active_self_id=str(account_state.get('active_self_id') or ''),
                generation=int(account_state.get('generation') or 0),
                expected_generation=expected_generation,
                duration_ms=0,
            )
            return {
                'ok': False,
                'status_code': 0,
                'body': {'error': generation_error},
                'error': generation_error,
                'duration_ms': 0,
                'transport': transport,
            }
        started_at = time.time()
        try:
            status_code, body = self._debug_call(path, payload, timeout)
            duration_ms = int((time.time() - started_at) * 1000)
            if not isinstance(body, dict):
                body = {}
            ok = self.is_success(body, status_code)
            res = {'ok': ok, 'status_code': status_code, 'body': body, 'error': '' if ok else 'snowluma_api_failed', 'duration_ms': duration_ms, 'transport': transport}
            audit('snowluma_api_call', transport=transport, action=path, ok=ok, status_code=status_code, retcode=body.get('retcode'), status=body.get('status'), message=preview_text(body.get('message', ''), 120), wording=preview_text(body.get('wording', ''), 120), duration_ms=duration_ms)
            return res
        except Exception as exc:
            duration_ms = int((time.time() - started_at) * 1000)
            audit('snowluma_api_call_failed', transport=transport, action=path, error=preview_text(str(exc), 300), duration_ms=duration_ms)
            return {'ok': False, 'status_code': 0, 'body': {'error': preview_text(str(exc), 300)}, 'error': 'exception', 'duration_ms': duration_ms, 'transport': transport}

    def call_background_api(self, action: str, payload: dict[str, Any], timeout: int = DEFAULT_TIMEOUT_SECONDS) -> dict[str, Any]:
        """Serialize non-urgent polling so Bridge/OIDB requests never overlap."""
        with self._background_poll_lock:
            return self.call_api(action, payload, timeout=timeout)

    def send_group_msg(self, group_id: str | int, message: str, *, expected_generation: int | None = None) -> dict[str, Any]:
        return self.call_api('send_group_msg', {'group_id': int(group_id), 'message': str(message or '')}, expected_generation=expected_generation)

    def send_private_msg(self, user_id: str | int, message: str, *, expected_generation: int | None = None) -> dict[str, Any]:
        return self.call_api('send_private_msg', {'user_id': int(user_id), 'message': str(message or '')}, expected_generation=expected_generation)

    def send_group_segments(self, group_id: str | int, segments: list[dict[str, Any]], *, expected_generation: int | None = None) -> dict[str, Any]:
        items = list(segments or [])
        payload = {'group_id': int(group_id), 'message': items}
        timeout = _segments_timeout(items)
        result = self.call_api('send_group_msg', payload, timeout=timeout, expected_generation=expected_generation)
        has_audio = any(
            isinstance(segment, dict)
            and str(segment.get('type') or '').strip().lower() in {'record', 'voice', 'audio'}
            for segment in items
        )
        body = result.get('body') if isinstance(result.get('body'), dict) else {}
        detail = f"{body.get('message', '')} {body.get('wording', '')} {result.get('error', '')}".lower()
        if bool(result.get('ok')) or not has_audio or 'no packet sender attached' not in detail:
            return result
        audit(
            'snowluma_group_audio_packet_sender_retry',
            group_id=safe_group_id(group_id),
            delay_seconds=PACKET_SENDER_RECOVERY_DELAY_SECONDS,
            expected_generation=expected_generation,
        )
        time.sleep(PACKET_SENDER_RECOVERY_DELAY_SECONDS)
        return self.call_api('send_group_msg', payload, timeout=timeout, expected_generation=expected_generation)

    def send_private_segments(self, user_id: str | int, segments: list[dict[str, Any]], *, expected_generation: int | None = None) -> dict[str, Any]:
        items = list(segments or [])
        return self.call_api('send_private_msg', {'user_id': int(user_id), 'message': items}, timeout=_segments_timeout(items), expected_generation=expected_generation)

    def send_private_forward_msg(self, user_id: str | int, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return self.call_api('send_private_forward_msg', {'user_id': int(user_id), 'messages': list(messages or [])}, timeout=30)

    def upload_private_file(self, user_id: str | int, file_path: str, name: str) -> dict[str, Any]:
        return self.call_api('upload_private_file', {'user_id': int(user_id), 'file': str(file_path or ''), 'name': str(name or '')}, timeout=30)

    def upload_image_to_qun_album(self, group_id: str | int, album_id: str, album_name: str, file_path: str) -> dict[str, Any]:
        file_value = str(file_path or '').strip()
        if file_value and not file_value.startswith(('http://', 'https://', 'base64://')):
            try:
                candidate = Path(file_value.replace('file://', '')).resolve() if file_value.startswith('file://') else Path(file_value).resolve()
                if candidate.exists() and candidate.is_file():
                    file_value = str(candidate)
                    audit(
                        'snowluma_album_upload_local_file_path_prepared',
                        group_id=safe_group_id(group_id),
                        file_size=int(candidate.stat().st_size),
                    )
            except Exception as exc:
                audit('snowluma_album_upload_local_file_encode_failed', group_id=safe_group_id(group_id), error=preview_text(str(exc), 200))
        return self.call_api(
            'upload_image_to_qun_album',
            {
                'group_id': int(group_id),
                'album_id': str(album_id or ''),
                'album_name': str(album_name or ''),
                'file': file_value,
            },
            timeout=MEDIA_SEGMENT_TIMEOUT_SECONDS,
        )

    def set_input_status(self, user_id: str | int, event_type: int = 1) -> dict[str, Any]:
        return self.call_api('set_input_status', {'user_id': int(user_id), 'event_type': int(event_type)}, timeout=3)

    def send_poke(self, user_id: str | int, group_id: str | int | None = None) -> dict[str, Any]:
        if str(group_id or '').strip():
            payload = {'group_id': int(group_id), 'user_id': int(user_id)}
            audit('snowluma_group_poke_request', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id))
            return self.call_api('group_poke', payload, timeout=5)
        payload = {'user_id': int(user_id)}
        audit('snowluma_send_poke_request', group_id='', user_id=safe_user_id(user_id))
        return self.call_api('send_poke', payload, timeout=5)

    def delete_msg(self, message_id: str | int) -> dict[str, Any]:
        return self.call_api('delete_msg', {'message_id': int(message_id)}, timeout=5)

    def set_essence_msg(self, message_id: str | int) -> dict[str, Any]:
        audit('snowluma_set_essence_msg_request', message_id=str(message_id or '').strip())
        return self.call_api('set_essence_msg', {'message_id': int(message_id)}, timeout=5)

    def set_group_card(self, group_id: str | int, user_id: str | int, card: str) -> dict[str, Any]:
        audit('snowluma_set_group_card_request', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), card=preview_text(card, 80))
        return self.call_api('set_group_card', {'group_id': int(group_id), 'user_id': int(user_id), 'card': str(card or '')})

    def set_group_special_title(self, group_id: str | int, user_id: str | int, title: str, duration_seconds: int = -1) -> dict[str, Any]:
        audit('snowluma_set_group_special_title_request', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), title=preview_text(title, 40), duration_seconds=int(duration_seconds))
        return self.call_api('set_group_special_title', {'group_id': int(group_id), 'user_id': int(user_id), 'special_title': str(title or ''), 'duration': int(duration_seconds)})

    def set_group_ban(self, group_id: str | int, user_id: str | int, duration_seconds: int) -> dict[str, Any]:
        duration = max(0, int(duration_seconds or 0))
        audit('snowluma_set_group_ban_request', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), duration_seconds=duration)
        return self.call_api('set_group_ban', {'group_id': int(group_id), 'user_id': int(user_id), 'duration': duration})

    def get_group_member_info(self, group_id: str | int, user_id: str | int, no_cache: bool = False) -> dict[str, Any]:
        return self.call_api('get_group_member_info', {'group_id': int(group_id), 'user_id': int(user_id), 'no_cache': bool(no_cache)})

    @staticmethod
    def _member_info_data(response: dict[str, Any]) -> dict[str, Any]:
        body = response.get('body') if isinstance(response, dict) else {}
        if not isinstance(body, dict):
            return {}
        data = body.get('data')
        if isinstance(data, dict):
            return data
        return body

    @staticmethod
    def _clean_member_field(value: Any, max_chars: int = 80) -> str:
        text = str(value or '').strip()
        if not text:
            return ''
        return ' '.join(text.split())[:max_chars]

    def get_group_member_identity(self, group_id: str | int, user_id: str | int, no_cache: bool = False) -> dict[str, Any]:
        """Read QQ group member display identity from Snowluma's main member-info API.

        Snowluma/OneBot variants expose special titles as either `title` or
        `special_title`; keep both normalized so prompt builders do not guess.
        """
        response = self.get_group_member_info(group_id, user_id, no_cache=no_cache)
        data = self._member_info_data(response)
        title = self._clean_member_field(data.get('title') or data.get('special_title') or data.get('group_title') or data.get('honor_title'), 80)
        card = self._clean_member_field(data.get('card') or data.get('card_name'), 80)
        nickname = self._clean_member_field(data.get('nickname') or data.get('nick') or data.get('user_name'), 80)
        role = self._clean_member_field(data.get('role'), 40)
        return {
            'ok': bool(response.get('ok')) and bool(data),
            'group_id': str(group_id or ''),
            'user_id': str(user_id or ''),
            'card': card,
            'nickname': nickname,
            'title': title,
            'special_title': title,
            'role': role,
            'source': 'snowluma.get_group_member_info',
            'error': '' if bool(response.get('ok')) else str(response.get('error') or 'snowluma_api_failed'),
        }

    def get_group_member_list(self, group_id: str | int) -> dict[str, Any]:
        return self.call_api('get_group_member_list', {'group_id': int(group_id)})

    def get_group_member_identities(self, group_id: str | int) -> dict[str, Any]:
        """Read one group roster and normalize it into a user-id identity map."""
        response = self.get_group_member_list(group_id)
        body = response.get('body') if isinstance(response, dict) else {}
        data = body.get('data') if isinstance(body, dict) else None
        rows = data if isinstance(data, list) else []
        members: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            user_id = str(row.get('user_id') or '').strip()
            if not user_id:
                continue
            title = self._clean_member_field(row.get('title') or row.get('special_title') or row.get('group_title') or row.get('honor_title'), 80)
            members[user_id] = {
                'user_id': user_id,
                'card': self._clean_member_field(row.get('card') or row.get('card_name'), 80),
                'nickname': self._clean_member_field(row.get('nickname') or row.get('nick') or row.get('user_name'), 80),
                'title': title,
                'special_title': title,
                'role': self._clean_member_field(row.get('role'), 40),
            }
        return {
            'ok': bool(response.get('ok')) and isinstance(data, list),
            'group_id': str(group_id or ''),
            'members': members,
            'source': 'snowluma.get_group_member_list',
            'error': '' if bool(response.get('ok')) else str(response.get('error') or 'snowluma_api_failed'),
        }

    def get_stranger_info(self, user_id: str | int, no_cache: bool = False) -> dict[str, Any]:
        """Read the current QQ nickname for users who are not in the source group."""
        return self.call_api('get_stranger_info', {'user_id': int(user_id), 'no_cache': bool(no_cache)})

    def get_stranger_identity(self, user_id: str | int, no_cache: bool = False) -> dict[str, Any]:
        response = self.get_stranger_info(user_id, no_cache=no_cache)
        data = self._member_info_data(response)
        nickname = self._clean_member_field(data.get('nickname') or data.get('nick') or data.get('user_name'), 80)
        return {
            'ok': bool(response.get('ok')) and bool(data),
            'user_id': str(user_id or ''),
            'nickname': nickname,
            'source': 'snowluma.get_stranger_info',
            'error': '' if bool(response.get('ok')) else str(response.get('error') or 'snowluma_api_failed'),
        }

    def set_group_add_request(self, flag: str, sub_type: str = 'add', approve: bool = True, reason: str = '') -> dict[str, Any]:
        return self.call_api('set_group_add_request', {'flag': str(flag or ''), 'sub_type': str(sub_type or 'add'), 'approve': bool(approve), 'reason': str(reason or '')})

    def set_friend_add_request(self, flag: str, approve: bool = True, remark: str = '') -> dict[str, Any]:
        return self.call_api('set_friend_add_request', {'flag': str(flag or ''), 'approve': bool(approve), 'remark': str(remark or '')})

    def get_doubt_friends_add_request(self, count: int = 20) -> dict[str, Any]:
        return self.call_background_api('get_doubt_friends_add_request', {'count': int(count or 20)})

    def get_friend_list(self) -> dict[str, Any]:
        return self.call_background_api('get_friend_list', {})

    def get_friend_msg_history(self, user_id: str | int, count: int = 50) -> dict[str, Any]:
        return self.call_background_api(
            'get_friend_msg_history',
            {
                'user_id': int(user_id),
                'count': max(1, min(100, int(count or 50))),
                'reverse_order': False,
            },
        )

    def set_doubt_friends_add_request(self, flag: str, approve: bool = True) -> dict[str, Any]:
        return self.call_api('set_doubt_friends_add_request', {'flag': str(flag or ''), 'approve': bool(approve)})

    def get_msg(self, message_id: str | int) -> dict[str, Any]:
        return self.call_api('get_msg', {'message_id': int(message_id)})

    def get_forward_msg(self, forward_id: str | int) -> dict[str, Any]:
        fid = str(forward_id or '').strip()
        return self.call_api('get_forward_msg', {'message_id': fid})

    def get_file(self, file_id: str) -> dict[str, Any]:
        """Download a file from Snowluma using its file_id.

        Snowluma returns file info including the local path where the file
        was saved. The file_id comes from a 'file' type segment in an
        inbound QQ message.
        """
        fid = str(file_id or '').strip()
        return self.call_api('get_file', {'file_id': fid})


_CLIENT: SnowlumaClientService | None = None


def get_snowluma_client() -> SnowlumaClientService:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = SnowlumaClientService()
    return _CLIENT
