from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from alyx_interaction_runtime.app.runtime_paths import state_root
from typing import Any

from alyx_plugin_sdk import FrameworkBridge
from plugins.join_workflows.newcomer_followup import submit_join_notice

SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'alyx_interaction_runtime'
STATE_DIR = state_root() / 'join_request'
PENDING_CARD_PATH = STATE_DIR / 'pending_card_updates.json'
WELCOME_HISTORY_PATH = STATE_DIR / 'welcome_history.jsonl'
WELCOME_DEDUPE_PATH = STATE_DIR / 'welcome_dedupe.json'
PROCESSED_REQUESTS_PATH = STATE_DIR / 'processed_requests.json'
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('join workflows welcome framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def send_group_text(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_text(*args, **kwargs)


def send_group_image(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_image(*args, **kwargs)


def send_group_mixed_text_image(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_mixed_text_image(*args, **kwargs)


def _load_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        return json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def _append_history(payload: dict[str, Any]) -> None:
    WELCOME_HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
    with WELCOME_HISTORY_PATH.open('a', encoding='utf-8') as f:
        f.write(json.dumps(payload, ensure_ascii=False) + '\n')


def _cfg() -> dict[str, Any]:
    cfg = _framework_bridge().runtime_config()
    out = (cfg.get('join_welcome') or {}) if isinstance(cfg, dict) else {}
    if not out:
        legacy = (cfg.get('join_request') or {}) if isinstance(cfg, dict) else {}
        out = {
            'enabled': bool(legacy.get('enabled', False) and legacy.get('welcome_after_join', True)),
            'include_card_hint': True,
        }
    return out


def _enabled(group_id: str) -> bool:
    c = _cfg()
    if not bool(c.get('enabled', False)):
        return False
    gid = str(group_id or '').strip()
    return _framework_bridge().feature_enabled(gid, 'join_welcome')


def _dedupe_key(group_id: str, user_id: str, notice_id: str) -> str:
    if notice_id:
        return f'{group_id}:{user_id}:{notice_id}'
    day = datetime.now().strftime('%Y-%m-%d')
    return f'{group_id}:{user_id}:{day}'


def _build_message(user_id: str, pending_item: dict[str, Any] | None, rename_result: dict[str, Any] | None) -> str:
    mention = f'@{user_id}'
    base = f"欢迎 {mention} 加入军团喵！\n"
    pending = pending_item if isinstance(pending_item, dict) else None
    rename = rename_result if isinstance(rename_result, dict) else {}
    if pending:
        card = str(pending.get('card') or '').strip()
        division = str(pending.get('division') or '').strip()
        game_id = str(pending.get('game_id') or '').strip()
        if bool(rename.get('card_update_success', False)):
            return base + f"\n已根据你的申请信息设置群名片：\n{card}\n\n推荐名片格式：\nx团+【个性名】+游戏昵称\n\n发送 help / 帮助 可以查看 Alyx 功能。"
        return base + f"\n我识别到你的信息是：\n{card}\n\n但暂时没能自动修改群名片，请手动改成：\n{card}\n\n推荐名片格式：\nx团+【个性名】+游戏昵称"
    return base + "\n请将群名片改成：\nx团+【个性名】+游戏昵称\n\n发送 help / 帮助 可以查看 Alyx 功能。"


def _external_cfg(group_id: str) -> dict[str, Any]:
    c = _cfg()
    gm = c.get('group_templates') if isinstance(c.get('group_templates'), dict) else {}
    return gm.get(str(group_id or '').strip()) if isinstance(gm.get(str(group_id or '').strip()), dict) else {}


def _external_message(user_id: str, ecfg: dict[str, Any]) -> str:
    template = str(ecfg.get('message_template') or '').strip()
    mention = f'@{user_id}'
    if not template:
        template = (
            '欢迎 {mention} 加入 HHC 外部交流群喵。\n\n'
            '这里是 HHC 对外交流与入团意向沟通窗口，可用于了解军团信息、入团要求、审核流程，也可以进行约战、复盘、反馈和争议说明。\n\n'
            '如果你已确定入团，请扫描下方二维码加入主群，并按主群要求修改群名片。\n\n'
            '追团、投诉、争议复盘请自备录像、截图或战斗记录；没有材料又持续挑衅、带节奏或人身攻击的，默认按滋事处理，管理员可直接处理。\n\n'
            '添加我为好友可以获取军团助手服务哦；发送 help / 帮助 可以查看 Alyx 功能。'
        )
    return template.replace('{mention}', mention)


def _join_request_comment_for_new_member(group_id: str, user_id: str, pending_item: dict[str, Any] | None, rename_result: dict[str, Any] | None, event: dict[str, Any]) -> str:
    sources = [
        pending_item if isinstance(pending_item, dict) else {},
        rename_result if isinstance(rename_result, dict) else {},
        event if isinstance(event, dict) else {},
    ]
    for source in sources:
        for key in ('raw_comment', 'join_request_comment', 'comment', 'answer', 'message'):
            value = str(source.get(key) or '').strip()
            if value:
                return value

    processed = _load_json(PROCESSED_REQUESTS_PATH, {})
    if not isinstance(processed, dict):
        return ''
    matches: list[dict[str, Any]] = []
    for item in processed.values():
        if not isinstance(item, dict):
            continue
        if str(item.get('group_id') or '') == str(group_id) and str(item.get('user_id') or '') == str(user_id):
            matches.append(item)
    matches.sort(key=lambda x: str(x.get('approved_at') or x.get('claimed_at') or ''), reverse=True)
    for item in matches:
        value = str(item.get('raw_comment') or item.get('answer_text') or '').strip()
        if value:
            return value
    return ''


def _send_external_welcome(group_id: str, user_id: str, ecfg: dict[str, Any], audit) -> bool:
    msg = _external_message(user_id, ecfg)
    qr_path = str(ecfg.get('qr_image_path') or '').strip()
    send_qr = bool(ecfg.get('send_qr_image', False))
    qr_exists = bool(qr_path and Path(qr_path).expanduser().exists())
    if qr_path and not Path(qr_path).is_absolute():
        qr_file = (Path('/home/leon/OpenClawWorkspaces') / qr_path).resolve()
        qr_path = str(qr_file)
        qr_exists = qr_file.exists()
    audit('join_welcome_external_send_started', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': qr_exists})
    if send_qr and qr_exists:
        audit('join_welcome_external_qr_found', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': True})
        mixed = send_group_mixed_text_image(group_id, msg, qr_path, source='join_welcome_external_894271601', context={'user_id': user_id, 'group_id': group_id})
        if bool(mixed.get('success')):
            audit('join_welcome_external_send_success', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': True, 'mixed_success': True})
            return True
        audit('join_welcome_external_mixed_degraded', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': True, 'mixed_success': False})
        text_res = send_group_text(group_id, msg, source='join_welcome_external_894271601', context={'user_id': user_id, 'group_id': group_id})
        img_res = send_group_image(group_id, qr_path, source='join_welcome_external_894271601', context={'user_id': user_id, 'group_id': group_id})
        ok = bool(text_res.get('success')) and bool(img_res.get('success'))
        if ok:
            audit('join_welcome_external_send_success', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': True, 'mixed_success': False})
            return True
        audit('join_welcome_external_send_failed', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': True, 'mixed_success': False})
        return False
    if send_qr and not qr_exists:
        audit('join_welcome_external_qr_missing', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': False})
    text_res = send_group_text(group_id, msg, source='join_welcome_external_894271601', context={'user_id': user_id, 'group_id': group_id})
    ok = bool(text_res.get('success'))
    if ok:
        audit('join_welcome_external_send_success', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': qr_exists, 'mixed_success': False})
        return True
    audit('join_welcome_external_send_failed', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange', 'qr_image_path': qr_path, 'qr_exists': qr_exists, 'mixed_success': False})
    return False


def handle_group_increase(event: dict[str, Any], *, rename_result: dict[str, Any] | None, audit) -> dict[str, Any]:
    group_id = str(event.get('group_id') or '')
    user_id = str(event.get('user_id') or '')
    notice_id = str(event.get('notice_id') or event.get('message_id') or '')
    audit('join_welcome_notice_received', {'group_id': group_id, 'user_id': user_id})
    if not _enabled(group_id):
        audit('join_welcome_group_disabled', {'group_id': group_id, 'user_id': user_id})
        return {'handled': False, 'status': 'group_disabled'}

    dedupe = _load_json(WELCOME_DEDUPE_PATH, {})
    dedupe = dedupe if isinstance(dedupe, dict) else {}
    dk = _dedupe_key(group_id, user_id, notice_id)
    if dk in dedupe:
        audit('join_welcome_duplicate_skipped', {'group_id': group_id, 'user_id': user_id, 'dedupe_key': dk})
        return {'handled': True, 'status': 'duplicate'}

    pending = _load_json(PENDING_CARD_PATH, {})
    pending = pending if isinstance(pending, dict) else {}
    pitem = pending.get(f'{group_id}:{user_id}') if isinstance(pending.get(f'{group_id}:{user_id}'), dict) else None
    join_request_comment = _join_request_comment_for_new_member(group_id, user_id, pitem, rename_result, event)

    ecfg = _external_cfg(group_id)
    if str(group_id) == '894271601' and bool(ecfg.get('enabled', False)) and str(ecfg.get('template_type') or '') == 'external_exchange':
        audit('join_welcome_external_template_selected', {'group_id': group_id, 'user_id': user_id, 'template_type': 'external_exchange'})
        ok = _send_external_welcome(group_id, user_id, ecfg, audit)
    else:
        msg = _build_message(user_id, pitem, rename_result)
        audit('join_welcome_send_started', {'group_id': group_id, 'user_id': user_id, 'source': 'join_welcome'})
        res = send_group_text(group_id, msg, source='join_welcome', context={'user_id': user_id, 'matched_pending': bool(pitem), 'card_update_success': bool((rename_result or {}).get('card_update_success', False))})
        ok = bool(res.get('success', False))
    if ok:
        dedupe[dk] = {'group_id': group_id, 'user_id': user_id, 'at': datetime.utcnow().isoformat()}
        _save_json(WELCOME_DEDUPE_PATH, dedupe)
        _append_history({'event': 'welcome_sent', 'group_id': group_id, 'user_id': user_id, 'matched_pending': bool(pitem), 'card_update_success': bool((rename_result or {}).get('card_update_success', False))})
        audit('join_welcome_sent', {'group_id': group_id, 'user_id': user_id})
        if bool(_cfg().get('qqma_proactive_welcome', True)):
            try:
                notify = submit_join_notice(group_id=group_id, user_id=user_id, event_id=notice_id or dk, welcome_text=str(msg if 'msg' in locals() else ''), join_request_comment=join_request_comment)
                audit('join_welcome_qqma_followup_submitted', {'group_id': group_id, 'user_id': user_id, 'submitted': bool(notify.get('submitted')), 'session_key': str(notify.get('session_key') or ''), 'has_join_request_comment': bool(join_request_comment)})
            except Exception as exc:
                audit('join_welcome_qqma_followup_failed', {'group_id': group_id, 'user_id': user_id, 'error': str(exc)[:200]})
        return {'handled': True, 'status': 'sent'}
    audit('join_welcome_failed', {'group_id': group_id, 'user_id': user_id})
    return {'handled': True, 'status': 'failed'}
