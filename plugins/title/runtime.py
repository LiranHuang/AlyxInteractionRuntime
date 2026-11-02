from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from alyx_plugin_sdk import FrameworkBridge

from alyx_interaction_runtime.app.audit_logger import audit, preview_text, safe_group_id, safe_user_id
from alyx_interaction_runtime.app.config_service import get_feature_config
from plugins.economy.state.merit_ledger import STATE_DIR
from plugins.economy.state.merit_economy import EconomyError, fund_receive_user
from plugins.economy.merit_messages import append_merit_balance_hint
from alyx_interaction_runtime.app.snowluma_client import get_snowluma_client
from alyx_interaction_runtime.app.snowluma_account_runtime import is_bot_user_id

BOT_QQ_IDS = {'2267236706'}  # Legacy public constant; runtime checks use is_bot_user_id().

_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('title framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def send_group_text(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_text(*args, **kwargs)

STATE_PATH = STATE_DIR / 'title_customizations.json'
LOCK_PATH = STATE_DIR / 'title_customizations.lock'
MAX_TITLE_CHARS = 6
PENDING_TTL_SECONDS = 600
EXPIRE_CHECK_INTERVAL_SECONDS = 300

TITLE_CARD_PRODUCTS: dict[str, dict[str, Any]] = {
    'custom_title_7d': {
        'product_id': 'custom_title_7d',
        'name': '定制头衔卡(7天)',
        'aliases': ['定制头衔卡7天', '7天定制头衔卡', '头衔卡7天', '定制头衔7天'],
        'category': 'title_customization',
        'price_merit': 15,
        'duration_days': 7,
        'enabled': True,
        'delivery_mode': 'title_customization',
        'description': '购买后 10 分钟内发送“头衔 确认”，头衔最多 6 字。',
    },
    'custom_title_30d': {
        'product_id': 'custom_title_30d',
        'name': '定制头衔卡(30天)',
        'aliases': ['定制头衔卡30天', '30天定制头衔卡', '头衔卡30天', '定制头衔30天'],
        'category': 'title_customization',
        'price_merit': 50,
        'duration_days': 30,
        'enabled': True,
        'delivery_mode': 'title_customization',
        'description': '购买后 10 分钟内发送“头衔 确认”，头衔最多 6 字。',
    },
}


class _FileLock:
    def __enter__(self):
        import fcntl
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self
    def __exit__(self, exc_type, exc, tb):
        import fcntl
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(dt: datetime | None = None) -> str:
    return (dt or _now()).isoformat()


def _parse_iso(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value or '').replace('Z', '+00:00'))
    except Exception:
        return None


def _load_unlocked() -> dict[str, Any]:
    if not STATE_PATH.exists():
        return {'version': 1, 'pending': {}, 'active': {}, 'last_expire_check_at': ''}
    try:
        data = json.loads(STATE_PATH.read_text(encoding='utf-8'))
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    data.setdefault('version', 1)
    data.setdefault('pending', {})
    data.setdefault('active', {})
    data.setdefault('last_expire_check_at', '')
    if not isinstance(data.get('pending'), dict):
        data['pending'] = {}
    if not isinstance(data.get('active'), dict):
        data['active'] = {}
    return data


def _save_unlocked(data: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix='title_customizations.', suffix='.tmp', dir=str(STATE_PATH.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, STATE_PATH)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _norm_query(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '').strip()).lower()


def find_title_product(query: str) -> dict[str, Any] | None:
    q = _norm_query(query)
    if not q:
        return None
    for product in TITLE_CARD_PRODUCTS.values():
        candidates = [product.get('product_id'), product.get('name'), *(product.get('aliases') or [])]
        for value in candidates:
            c = _norm_query(str(value or ''))
            if c and (q == c or q in c or c in q):
                return dict(product)
    return None


def strip_bot_at(text: str, ctx: dict[str, Any]) -> str:
    result = str(text or '').strip()
    for seg in ctx.get('message_segments', []) or []:
        if not isinstance(seg, dict) or seg.get('type') != 'at':
            continue
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        qq = str(data.get('qq') or '').strip()
        if is_bot_user_id(qq):
            for token in (str(data.get('name') or ''), qq, str(data.get('display') or '')):
                token = token.strip()
                if token:
                    result = result.replace(f'@{token}', '').strip()
    return result.strip()


def _pending_key(group_id: str, user_id: str) -> str:
    return f'{str(group_id or "").strip()}:{str(user_id or "").strip()}'


def format_shop_lines() -> list[str]:
    rows = list(TITLE_CARD_PRODUCTS.values())
    return [f"- {p['name']}：{int(p['price_merit'])} 功勋（自动定制，最多 6 字）" for p in rows if p.get('enabled')]


def start_purchase(user_id: str, group_id: str, product_query: str, operator_user_id: str = 'title_customization') -> str | None:
    product = find_title_product(product_query)
    if not product:
        return None
    if not str(group_id or '').strip():
        return '定制头衔卡只能在群里购买和使用喵。'
    price = int(product.get('price_merit') or 0)
    days = int(product.get('duration_days') or 0)
    try:
        wallet, _tx = fund_receive_user(user_id, price, f"铁血军火库购买：{product.get('name')}", operator_user_id=operator_user_id, tx_type='title_card_purchase')
    except EconomyError as exc:
        if 'insufficient available merit' in str(exc):
            return append_merit_balance_hint(f'功勋不足喵。{product.get("name")} 需要 {price} 功勋。')
        return f'购买失败：{exc}'
    pending = {
        'group_id': str(group_id or '').strip(),
        'user_id': str(user_id or '').strip(),
        'product_id': str(product.get('product_id') or ''),
        'product_name': str(product.get('name') or ''),
        'price_merit': price,
        'duration_days': days,
        'created_at': _iso(),
        'expires_at': _iso(_now() + timedelta(seconds=PENDING_TTL_SECONDS)),
    }
    with _FileLock():
        data = _load_unlocked()
        data['pending'][_pending_key(group_id, user_id)] = pending
        _save_unlocked(data)
    audit('title_customization_pending_started', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), product_id=pending['product_id'], price_merit=price, duration_days=days)
    return f'购买成功：{product.get("name")}。已扣除 {price} 功勋，剩余功勋：{int(wallet.get("available", 0) or 0)}。\n请输入你想定制的头衔（6字内）+“确认”。\n例：本群指定南梁 确认\n10分钟内有效。'


def _parse_confirm(text: str) -> str:
    value = str(text or '').strip()
    if not value.endswith('确认'):
        return ''
    title = value[:-2].strip()
    title = re.sub(r'\s+', '', title)
    return title


def _active_key(group_id: str, user_id: str) -> str:
    return _pending_key(group_id, user_id)


def _set_group_title(group_id: str, user_id: str, title: str, duration_seconds: int) -> dict[str, Any]:
    client = get_snowluma_client()
    if hasattr(client, 'set_group_special_title'):
        return client.set_group_special_title(group_id, user_id, title, duration_seconds)  # type: ignore[attr-defined]
    return client.call_api('set_group_special_title', {
        'group_id': int(group_id),
        'user_id': int(user_id),
        'special_title': str(title or ''),
        'duration': int(duration_seconds),
    })


def _owner_ids_from_member_list(group_id: str) -> list[str]:
    try:
        res = get_snowluma_client().get_group_member_list(group_id)
    except Exception:
        return []
    body = res.get('body') if isinstance(res, dict) else {}
    data = body.get('data') if isinstance(body, dict) else None
    rows = data if isinstance(data, list) else []
    out: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        role = str(row.get('role') or '').strip().lower()
        if role in {'owner', '群主'}:
            uid = str(row.get('user_id') or '').strip()
            if uid and uid not in out:
                out.append(uid)
    return out


def group_owner_ids(group_id: str) -> list[str]:
    cfg = get_feature_config('title_customization')
    configured = cfg.get('group_owner_ids') if isinstance(cfg.get('group_owner_ids'), dict) else {}
    ids = [str(x).strip() for x in list(configured.get(str(group_id or '').strip(), []) or []) if str(x).strip()] if isinstance(configured, dict) else []
    return ids or _owner_ids_from_member_list(group_id)


def _owner_notice(group_id: str, text: str, source: str, user_id: str) -> None:
    owners = group_owner_ids(group_id)
    if owners:
        send_group_text(group_id, text, source=source, context={'group_id': group_id, 'user_id': user_id}, mention_user_ids=owners)
    else:
        send_group_text(group_id, '群主请处理：' + text, source=source, context={'group_id': group_id, 'user_id': user_id})


def confirm_title(content: str, ctx: dict[str, Any]) -> dict[str, Any] | None:
    group_id = str(ctx.get('group_id') or '').strip()
    user_id = str(ctx.get('user_id') or '').strip()
    if not group_id or not user_id:
        return None
    text = strip_bot_at(str(content or '').strip(), ctx)
    title = _parse_confirm(text)
    key = _pending_key(group_id, user_id)
    with _FileLock():
        data = _load_unlocked()
        pending = data.get('pending', {}).get(key) if isinstance(data.get('pending'), dict) else None
        if not isinstance(pending, dict):
            return None
        expires_at = _parse_iso(pending.get('expires_at'))
        if expires_at and expires_at < _now():
            data['pending'].pop(key, None)
            _save_unlocked(data)
            return {'handled': True, 'reply': '这次头衔定制确认已超时喵。请重新购买定制头衔卡。'}
        if not title:
            return None
        if len(title) > MAX_TITLE_CHARS:
            return {'handled': True, 'reply': f'头衔最多 {MAX_TITLE_CHARS} 字喵。请重新发送：头衔 确认'}
        if any(ch in title for ch in '\r\n\t'):
            return {'handled': True, 'reply': '头衔不能包含换行或控制字符喵。'}
        duration_days = int(pending.get('duration_days') or 0)
        active = {
            'group_id': group_id,
            'user_id': user_id,
            'title': title,
            'duration_days': duration_days,
            'duration_seconds': duration_days * 86400,
            'activated_at': _iso(),
            'expires_at': _iso(_now() + timedelta(days=duration_days)),
            'status': 'active',
            'product_id': str(pending.get('product_id') or ''),
        }
        data['pending'].pop(key, None)
        data['active'][_active_key(group_id, user_id)] = active
        _save_unlocked(data)
    res = _set_group_title(group_id, user_id, title, duration_days * 86400)
    if bool(res.get('ok')):
        audit('title_customization_set_success', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), title=preview_text(title, 20), duration_days=duration_days)
        return {'handled': True, 'reply': f'头衔已设置为“{title}”，有效期 {duration_days} 天喵。'}
    audit('title_customization_set_failed', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), title=preview_text(title, 20), duration_days=duration_days, error=str(res.get('error') or ''), body=preview_text(str(res.get('body') or ''), 160))
    _owner_notice(group_id, f'请帮 {user_id} 设置群头衔“{title}”，有效期 {duration_days} 天。Alyx 自动设置失败，可能缺少权限。', 'title_customization_owner_set_request', user_id)
    return {'handled': True, 'reply': f'已记录头衔“{title}”，但 Alyx 暂时没有权限直接设置。已提醒群主处理喵。'}


def check_expirations(force: bool = False) -> list[dict[str, Any]]:
    now = _now()
    notices: list[dict[str, Any]] = []
    with _FileLock():
        data = _load_unlocked()
        last = _parse_iso(data.get('last_expire_check_at'))
        if not force and last and (now - last).total_seconds() < EXPIRE_CHECK_INTERVAL_SECONDS:
            return []
        data['last_expire_check_at'] = _iso(now)
        for key, item in list((data.get('active') or {}).items()):
            if not isinstance(item, dict) or str(item.get('status') or '') != 'active':
                continue
            expires_at = _parse_iso(item.get('expires_at'))
            if not expires_at or expires_at > now:
                continue
            item['status'] = 'expiring'
            item['expired_at'] = _iso(now)
            data['active'][key] = item
            notices.append(dict(item))
        _save_unlocked(data)
    for item in notices:
        group_id = str(item.get('group_id') or '')
        user_id = str(item.get('user_id') or '')
        title = str(item.get('title') or '')
        res = _set_group_title(group_id, user_id, '', -1)
        with _FileLock():
            data = _load_unlocked()
            key = _active_key(group_id, user_id)
            current = data.get('active', {}).get(key) if isinstance(data.get('active'), dict) else None
            if isinstance(current, dict):
                if bool(res.get('ok')):
                    current['status'] = 'revoked'
                    current['revoked_at'] = _iso(_now())
                else:
                    current['status'] = 'expired_notified'
                    current['expired_notified_at'] = _iso(_now())
                data['active'][key] = current
                _save_unlocked(data)
        if bool(res.get('ok')):
            audit('title_customization_expiry_revoked', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), title=preview_text(title, 20))
        else:
            _owner_notice(group_id, f'请撤回 {user_id} 的群头衔“{title}”，定制头衔卡已到期。', 'title_customization_owner_revoke_request', user_id)
            audit('title_customization_expiry_owner_notified', group_id=safe_group_id(group_id), user_id=safe_user_id(user_id), title=preview_text(title, 20))
    return notices


def try_handle(content: str, context: dict[str, Any] | None = None) -> str | dict[str, Any] | None:
    ctx = context or {}
    check_expirations()
    return confirm_title(content, ctx)
