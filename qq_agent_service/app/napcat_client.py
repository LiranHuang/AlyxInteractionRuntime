from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import yaml

from qq_agent_service.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id

QQAGENT_ROOT = Path('/home/leon/OpenClawWorkspaces/QQAgent')
NAPCAT_CFG_PATH = QQAGENT_ROOT / 'config' / 'adapters' / 'napcat.yaml'


class NapCatClientService:
    def __init__(self) -> None:
        cfg = yaml.safe_load(NAPCAT_CFG_PATH.read_text(encoding='utf-8')) or {}
        nap = cfg.get('napcat', {}) if isinstance(cfg, dict) else {}
        self.api_base = str(nap.get('api_base', 'http://127.0.0.1:3001')).rstrip('/')
        self.auth = nap.get('auth', {}) if isinstance(nap.get('auth'), dict) else {}

    def _headers(self) -> dict[str, str]:
        headers = {'Content-Type': 'application/json'}
        if self.auth.get('enabled') and self.auth.get('token'):
            headers[str(self.auth.get('header_name', 'Authorization'))] = str(self.auth.get('token'))
        return headers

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

    def call_api(self, action: str, payload: dict[str, Any], timeout: int = 12) -> dict[str, Any]:
        path = f"/{str(action).lstrip('/')}"
        url = f'{self.api_base}{path}'
        try:
            r = httpx.post(url, json=payload, headers=self._headers(), timeout=timeout)
            body = r.json() if r.text else {}
            if not isinstance(body, dict):
                body = {'raw': preview_text(r.text, 300)}
            ok = self.is_success(body, r.status_code)
            res = {'ok': ok, 'status_code': r.status_code, 'body': body, 'error': '' if ok else 'napcat_api_failed'}
            audit('napcat_api_call', action=path, ok=ok, status_code=r.status_code, retcode=body.get('retcode'), status=body.get('status'), message=preview_text(body.get('message', ''), 120), wording=preview_text(body.get('wording', ''), 120))
            return res
        except Exception as exc:
            audit('napcat_api_call_failed', action=path, error=preview_text(str(exc), 300))
            return {'ok': False, 'status_code': 0, 'body': {'error': preview_text(str(exc), 300)}, 'error': 'exception'}

    def send_group_msg(self, group_id: str | int, message: str) -> dict[str, Any]:
        return self.call_api('send_group_msg', {'group_id': int(group_id), 'message': str(message or '')})

    def send_private_msg(self, user_id: str | int, message: str) -> dict[str, Any]:
        return self.call_api('send_private_msg', {'user_id': int(user_id), 'message': str(message or '')})

    def send_group_segments(self, group_id: str | int, segments: list[dict[str, Any]]) -> dict[str, Any]:
        return self.call_api('send_group_msg', {'group_id': int(group_id), 'message': list(segments or [])})

    def send_private_segments(self, user_id: str | int, segments: list[dict[str, Any]]) -> dict[str, Any]:
        return self.call_api('send_private_msg', {'user_id': int(user_id), 'message': list(segments or [])})

    def send_private_forward_msg(self, user_id: str | int, messages: list[dict[str, Any]]) -> dict[str, Any]:
        return self.call_api('send_private_forward_msg', {'user_id': int(user_id), 'messages': list(messages or [])}, timeout=30)

    def upload_private_file(self, user_id: str | int, file_path: str, name: str) -> dict[str, Any]:
        return self.call_api('upload_private_file', {'user_id': int(user_id), 'file': str(file_path or ''), 'name': str(name or '')}, timeout=30)

    def set_input_status(self, user_id: str | int, event_type: int = 1) -> dict[str, Any]:
        return self.call_api('set_input_status', {'user_id': int(user_id), 'event_type': int(event_type)}, timeout=3)

    def delete_msg(self, message_id: str | int) -> dict[str, Any]:
        return self.call_api('delete_msg', {'message_id': int(message_id)}, timeout=5)

    def set_group_card(self, group_id: str | int, user_id: str | int, card: str) -> dict[str, Any]:
        audit('napcat_set_group_card_request', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), card=preview_text(card, 80))
        return self.call_api('set_group_card', {'group_id': int(group_id), 'user_id': int(user_id), 'card': str(card or '')})

    def set_group_special_title(self, group_id: str | int, user_id: str | int, title: str, duration_seconds: int = -1) -> dict[str, Any]:
        audit('napcat_set_group_special_title_request', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), title=preview_text(title, 40), duration_seconds=int(duration_seconds))
        return self.call_api('set_group_special_title', {'group_id': int(group_id), 'user_id': int(user_id), 'special_title': str(title or ''), 'duration': int(duration_seconds)})

    def set_group_ban(self, group_id: str | int, user_id: str | int, duration_seconds: int) -> dict[str, Any]:
        duration = max(0, int(duration_seconds or 0))
        audit('napcat_set_group_ban_request', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), duration_seconds=duration)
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
        """Read QQ group member display identity from NapCat's main member-info API.

        NapCat/OneBot variants expose special titles as either `title` or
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
            'source': 'napcat.get_group_member_info',
            'error': '' if bool(response.get('ok')) else str(response.get('error') or 'napcat_api_failed'),
        }

    def get_group_member_list(self, group_id: str | int) -> dict[str, Any]:
        return self.call_api('get_group_member_list', {'group_id': int(group_id)})

    def set_group_add_request(self, flag: str, sub_type: str = 'add', approve: bool = True, reason: str = '') -> dict[str, Any]:
        return self.call_api('set_group_add_request', {'flag': str(flag or ''), 'sub_type': str(sub_type or 'add'), 'approve': bool(approve), 'reason': str(reason or '')})

    def set_friend_add_request(self, flag: str, approve: bool = True, remark: str = '') -> dict[str, Any]:
        return self.call_api('set_friend_add_request', {'flag': str(flag or ''), 'approve': bool(approve), 'remark': str(remark or '')})

    def get_msg(self, message_id: str | int) -> dict[str, Any]:
        return self.call_api('get_msg', {'message_id': int(message_id)})

    def get_forward_msg(self, forward_id: str | int) -> dict[str, Any]:
        fid = str(forward_id or '').strip()
        return self.call_api('get_forward_msg', {'message_id': fid})


_CLIENT: NapCatClientService | None = None


def get_napcat_client() -> NapCatClientService:
    global _CLIENT
    if _CLIENT is None:
        _CLIENT = NapCatClientService()
    return _CLIENT
