from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

SCRIPT_PATH = Path('/home/leon/OpenClawWorkspaces/QQManagerAgent/scripts/memory_cleanup.py')
MASTER_USER_ID = '534612161'


def _run_script(*args: str) -> dict:
    proc = subprocess.run(
        ['python3', str(SCRIPT_PATH), *args],
        capture_output=True,
        text=True,
        timeout=120,
    )
    if proc.returncode != 0:
        return {'ok': False, 'error': (proc.stderr or proc.stdout or 'script_failed')[:500]}
    try:
        return {'ok': True, 'data': json.loads(proc.stdout or '{}')}
    except Exception:
        return {'ok': False, 'error': (proc.stdout or 'invalid_json')[:500]}


def _is_master(context: dict | None) -> bool:
    return str((context or {}).get('user_id', '') or '') == MASTER_USER_ID


def _extract_target_ids(text: str, context: dict | None) -> tuple[str, str]:
    group_id = str((context or {}).get('group_id', '') or '')
    mentions = [m for m in list((context or {}).get('message_segments', []) or []) if isinstance(m, dict) and str(m.get('type') or '') == 'at']
    for seg in mentions:
        data = seg.get('data', {}) if isinstance(seg.get('data'), dict) else {}
        uid = str(data.get('qq') or data.get('user_id') or '').strip()
        if uid and uid != '2267236706':
            return uid, group_id
    m = re.search(r'(?<!\d)(\d{5,12})(?!\d)', text)
    return (m.group(1), group_id) if m else ('', group_id)


def _preview_reply(data: dict) -> str:
    counts = data.get('action_counts', {}) if isinstance(data.get('action_counts'), dict) else {}
    categories = data.get('category_counts', {}) if isinstance(data.get('category_counts'), dict) else {}
    scope = str(data.get('scope', '') or '')
    return (
        '记忆清理预览喵：\n'
        + (f'范围：{scope}\n' if scope else '')
        + f'扫描条目：{int(data.get("total_entries", 0) or 0)}\n'
        f'compress：{int(counts.get("compress", 0) or 0)}\n'
        f'archive：{int(counts.get("archive", 0) or 0)}\n'
        f'core_memory：{int(categories.get("core_memory", 0) or 0)}\n'
        f'group_profile：{int(categories.get("group_profile", 0) or 0)}\n'
        f'preference_memory：{int(categories.get("preference_memory", 0) or 0)}\n'
        f'transient_memory：{int(categories.get("transient_memory", 0) or 0)}\n'
        f'deprecated_memory：{int(categories.get("deprecated_memory", 0) or 0)}\n'
        '当前仅预览，没有改文件。'
    )


def _archive_reply(data: dict) -> str:
    counts = data.get('action_counts', {}) if isinstance(data.get('action_counts'), dict) else {}
    return (
        '记忆清理已执行喵：\n'
        f'compress：{int(counts.get("compress", 0) or 0)}\n'
        f'archive：{int(counts.get("archive", 0) or 0)}\n'
        '本轮只做 archive / compress，没有永久删除。'
    )


def _report_reply(data: dict) -> str:
    report_path = str(data.get('report_path', '') or '').strip()
    archive_dir = str(data.get('archive_dir', '') or '').strip()
    if not report_path:
        return '还没有记忆清理报告喵。'
    return (
        '最近一次记忆清理报告喵：\n'
        f'报告：{Path(report_path).name}\n'
        f'归档：{Path(archive_dir).name if archive_dir else "dry-run"}'
    )


def _restore_reply(data: dict) -> str:
    if not data.get('restored'):
        return '没有可恢复的上次记忆清理记录喵。'
    return f'已恢复上次记忆清理喵，恢复文件数：{int(data.get("restored_files", 0) or 0)}'


def try_handle(content: str, context: dict | None = None) -> str | dict | None:
    text = str(content or '').strip()
    accepted = {'记忆清理预览', '执行记忆清理', '查看记忆清理报告', '恢复上次记忆清理'}
    if not any(text.startswith(x) for x in accepted) and not text.startswith('清理'):
        return None

    user_id = str((context or {}).get('user_id', '') or '')
    target_user_id, target_group_id = _extract_target_ids(text, context)
    scoped = ('@' in text) or ('用户' in text) or bool(target_user_id)

    if text.startswith('记忆清理预览'):
        args = ['--dry-run']
        if scoped and target_user_id:
            args += ['--user-id', target_user_id]
            if target_group_id:
                args += ['--group-id', target_group_id]
        elif scoped:
            args += ['--user-id', user_id]
            if target_group_id:
                args += ['--group-id', target_group_id]
        if scoped and user_id != target_user_id and not _is_master(context):
            return '只有系统维护者可以预览他人记忆清理喵。'
        result = _run_script(*args)
        return _preview_reply(result.get('data', {})) if result.get('ok') else '记忆清理预览失败喵。'

    if text.startswith('执行记忆清理') or text.startswith('清理'):
        args = ['--archive']
        if target_user_id:
            args += ['--user-id', target_user_id]
            if target_group_id:
                args += ['--group-id', target_group_id]
        if target_user_id and user_id != target_user_id and not _is_master(context):
            return '只有系统维护者可以清理他人记忆喵。'
        if not target_user_id and not _is_master(context):
            return '这个指令现在只给主人开放喵。'
        result = _run_script(*args)
        return _archive_reply(result.get('data', {})) if result.get('ok') else '执行记忆清理失败喵。'

    if text.startswith('查看记忆清理报告'):
        if not _is_master(context):
            return '这个记忆清理指令现在只给主人开放喵。'
        result = _run_script('--report-latest')
        return _report_reply(result.get('data', {})) if result.get('ok') else '读取记忆清理报告失败喵。'

    if text.startswith('恢复上次记忆清理') or text.startswith('恢复'):
        if target_user_id and not _is_master(context):
            return '只有系统维护者可以恢复他人记忆喵。'
        args = ['--restore-latest']
        if target_user_id:
            args += ['--user-id', target_user_id]
            if target_group_id:
                args += ['--group-id', target_group_id]
        if not _is_master(context):
            return '这个记忆清理指令现在只给主人开放喵。'
        result = _run_script(*args)
        return _restore_reply(result.get('data', {})) if result.get('ok') else '恢复上次记忆清理失败喵。'

    return None
