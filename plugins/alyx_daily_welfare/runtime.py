from __future__ import annotations

import json
import re
import threading
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import yaml

from qqa_plugin_sdk import FrameworkBridge
from qq_agent_service.app.audit_logger import audit, safe_group_id
from qq_agent_service.app.config_service import active_agent_session_key, get_persistent_backend_config
from qq_agent_service.app.model_backend import generate_reply as generate_model_reply
from qq_agent_service.app.reply_normalizer import normalize_model_reply_with_metadata


SERVICE_ROOT = Path(__file__).resolve().parents[2] / 'qq_agent_service'
PLUGIN_CONFIG_PATH = SERVICE_ROOT / 'config' / 'plugins.yaml'
DEFAULT_STATE_DIR = SERVICE_ROOT / 'state' / 'plugins' / 'alyx_daily_welfare'
ALLOWED_MEDIA_ROOT = (SERVICE_ROOT / 'assets' / 'nfsw_image').resolve()
DEFAULT_SCHEDULE = {'morning': '08:30', 'evening': '20:30'}
_LOCK = threading.RLock()
_CONFIG: dict[str, Any] = {}
_STATE_DIR = DEFAULT_STATE_DIR
_WORKERS: dict[str, threading.Thread] = {}
_MEDIA_LINE = re.compile(r'^MEDIA:(.+)$', re.MULTILINE)
_WAI_PROMPT_LINE = re.compile(r'^WAI_PROMPT:(.+)$', re.MULTILINE)
_WAI_SERVICE: Any | None = None
_WAI_SERVICE_PROVIDER: Callable[[], Any] | None = None
_MEMORY_SERVICE_PROVIDER: Callable[[], Any] | None = None
_FRAMEWORK_BRIDGE: FrameworkBridge | None = None
_ENCOURAGEMENT_RE = re.compile(r'加油|稳稳(?:拿下|向前|推进)|继续努力|坚持住|冲(?:呀|鸭|一把|起来)|祝(?:愿)?|别忘|记得')
_AUDIENCE_RE = re.compile(r'团友|大家|各位|你们?|我们|小伙伴|车长|正在[^，。！？]{0,12}的(?:人|朋友|团友|大家)')
_DANGLING_OPEN_RE = re.compile(r'^(?:团友们?|大家)?(?:刚才|练完|忙完|打完|看完|又|还在|这样)')


class WelfareDependencyUnavailable(RuntimeError):
    """A process-local plugin dependency has not been rebuilt yet."""


def configure_framework_bridge(bridge: FrameworkBridge | None) -> None:
    global _FRAMEWORK_BRIDGE
    _FRAMEWORK_BRIDGE = bridge


def _framework_bridge() -> FrameworkBridge:
    if _FRAMEWORK_BRIDGE is None:
        raise RuntimeError('alyx daily welfare framework bridge is not configured')
    return _FRAMEWORK_BRIDGE


def send_group_reply(*args: Any, **kwargs: Any) -> dict[str, Any]:
    return _framework_bridge().send_group_reply(*args, **kwargs)


def configure(
    config: dict[str, Any] | None,
    *,
    state_dir: str | Path | None = None,
    wai_service: Any | None = None,
    wai_service_provider: Callable[[], Any] | None = None,
    memory_service_provider: Callable[[], Any] | None = None,
) -> None:
    global _CONFIG, _STATE_DIR, _WAI_SERVICE, _WAI_SERVICE_PROVIDER, _MEMORY_SERVICE_PROVIDER
    with _LOCK:
        _CONFIG = dict(config or {})
        _MEMORY_SERVICE_PROVIDER = memory_service_provider
        candidate = Path(state_dir) if state_dir else DEFAULT_STATE_DIR
        _STATE_DIR = candidate if candidate.is_absolute() else SERVICE_ROOT.parent / candidate
        if wai_service_provider is not None:
            _WAI_SERVICE_PROVIDER = wai_service_provider
            _WAI_SERVICE = None
        elif wai_service is not None:
            _WAI_SERVICE = wai_service
            _WAI_SERVICE_PROVIDER = None


def configure_wai_service(service: Any | None) -> None:
    global _WAI_SERVICE, _WAI_SERVICE_PROVIDER
    with _LOCK:
        _WAI_SERVICE = service
        _WAI_SERVICE_PROVIDER = None


def _wai_service() -> Any:
    with _LOCK:
        provider = _WAI_SERVICE_PROVIDER
        service = _WAI_SERVICE
    if provider is not None:
        try:
            service = provider()
        except Exception as exc:
            raise WelfareDependencyUnavailable('comfyui_wai_plugin_unavailable') from exc
    if service is None:
        raise WelfareDependencyUnavailable('comfyui_wai_plugin_unavailable')
    return service


def _load_config_from_manifest() -> dict[str, Any]:
    try:
        raw = yaml.safe_load(PLUGIN_CONFIG_PATH.read_text(encoding='utf-8')) or {}
    except Exception:
        return {}
    entries = raw.get('plugins') if isinstance(raw, dict) else []
    for item in entries if isinstance(entries, list) else []:
        if isinstance(item, dict) and str(item.get('name') or '') == 'alyx_daily_welfare':
            cfg = item.get('config')
            return dict(cfg) if isinstance(cfg, dict) else {}
    return {}


def _config() -> dict[str, Any]:
    global _CONFIG
    with _LOCK:
        if not _CONFIG:
            _CONFIG = _load_config_from_manifest()
        return dict(_CONFIG)


def _state_path() -> Path:
    return _STATE_DIR / 'scheduler.json'


def _read_state() -> dict[str, Any]:
    path = _state_path()
    try:
        data = json.loads(path.read_text(encoding='utf-8')) if path.exists() else {}
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _write_state(data: dict[str, Any]) -> None:
    path = _state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True), encoding='utf-8')
    tmp.replace(path)


def _enabled_groups(cfg: dict[str, Any]) -> list[str]:
    scope = cfg.get('scope') if isinstance(cfg.get('scope'), dict) else {}
    disabled = {str(value).strip() for value in (scope.get('disabled_groups') or []) if str(value).strip()}
    groups = [str(value).strip() for value in (scope.get('enabled_groups') or []) if str(value).strip().isdigit()]
    return list(dict.fromkeys(group_id for group_id in groups if group_id not in disabled))


def _slot_minutes(value: Any) -> int | None:
    match = re.fullmatch(r'(\d{1,2}):(\d{2})', str(value or '').strip())
    if not match:
        return None
    hour, minute = int(match.group(1)), int(match.group(2))
    if hour > 23 or minute > 59:
        return None
    return hour * 60 + minute


def _due_claims(cfg: dict[str, Any], now: float, state: dict[str, Any], *, limit: int = 0) -> list[dict[str, Any]]:
    timezone_name = str(cfg.get('timezone') or 'Asia/Shanghai')
    local = datetime.fromtimestamp(now, ZoneInfo(timezone_name))
    today = local.strftime('%Y-%m-%d')
    current_minute = local.hour * 60 + local.minute
    schedule = cfg.get('schedule') if isinstance(cfg.get('schedule'), dict) else {}
    catchup = max(1, int(cfg.get('catchup_window_minutes') or 180))
    retry_seconds = max(30, int(cfg.get('retry_seconds') or 300))
    max_attempts = max(1, int(cfg.get('max_attempts') or 3))
    jobs = state.setdefault('jobs', {})
    due: list[dict[str, Any]] = []
    for slot, default_time in DEFAULT_SCHEDULE.items():
        if schedule and slot not in schedule:
            continue
        minute = _slot_minutes(schedule.get(slot, default_time))
        if minute is None or not (minute <= current_minute <= minute + catchup):
            continue
        for group_id in _enabled_groups(cfg):
            key = f'{today}:{slot}:{group_id}'
            item = jobs.get(key) if isinstance(jobs.get(key), dict) else {}
            status_value = str(item.get('status') or '')
            attempts = int(item.get('attempts') or 0)
            if status_value == 'sent' or attempts >= max_attempts:
                continue
            if status_value in {'claimed', 'running'} and now - float(item.get('claimed_at') or 0) < max(300, int(cfg.get('generation_timeout_seconds') or 240) + 60):
                continue
            if status_value in {'failed', 'waiting_dependency'} and now < float(item.get('next_retry_at') or 0):
                continue
            attempts += 1
            jobs[key] = {
                **item,
                'status': 'claimed',
                'group_id': group_id,
                'date': today,
                'slot': slot,
                'scheduled_time': str(schedule.get(slot, default_time)),
                'attempts': attempts,
                'claimed_at': now,
                'next_retry_at': now + retry_seconds,
            }
            due.append({'key': key, **jobs[key]})
            if limit > 0 and len(due) >= limit:
                return due
    return due


def _recent_context(group_id: str) -> dict[str, Any]:
    try:
        if _MEMORY_SERVICE_PROVIDER is None:
            return {'entries': []}
        context = _MEMORY_SERVICE_PROVIDER().get_group_recent_context(group_id=group_id, limit=40)
        return context if isinstance(context, dict) else {'entries': []}
    except Exception:
        return {'entries': []}


def _prompt(job: dict[str, Any]) -> str:
    slot = str(job.get('slot') or '')
    slot_cn = {'morning': '早间', 'noon': '午间', 'evening': '晚间'}.get(slot, '日常')
    test_note = '这是一次插件功能测试，最终文案末尾简短标注“（功能测试）”。' if bool(job.get('is_test')) else ''
    return (
        f'这是 Alyx 每日{slot_cn}生活福利图定时任务。{test_note}结合随附的群聊近期上下文，自主选择一个自然、有新鲜感的生活场景和一句对应状态文案；'
        '可以是心情分享、对群员的简短鼓励、当天群话题延伸，或经工具核实后的轻量社会新闻联想。若没有可靠热点就选日常生活，不要编造新闻。'
        '文案必须用 Alyx 可爱猫娘的第一人称口吻：活泼亲近、带一点轻傲娇或猫猫式关心，可自然使用“本猫”“喵”“呀”“啦”“～”等，但不要堆叠卖萌词。'
        '写成一到两句像在群里当面说的话，先交代画面中可见的当前场景、动作或心情，再自然地和团友互动；整段必须脱离聊天记录也能独立读懂。'
        '禁止凭空假设团友刚做完某件事，禁止使用“练完啦？”“刚才”“又”“还在”“这样”一类依赖缺失前文的开场；也不要写成生硬通知、口号或通用励志标语。'
        '例如可参考“窗边的晨风凉凉的，本猫来给团友们送早安啦～今天也要精神满满喵！”或“夜色已经落到窗边啦，团友们记得早点休息；才、才不是担心你们呢，喵”，但不要照抄。'
        '如果包含鼓励、祝愿或行动号召，必须明确写出对象，例如“团友们今天也要稳稳拿下”或“正在冲分的大家加油”；'
        '禁止使用“今天也稳稳拿下”“继续加油”这类缺少对象的悬空表达。\n'
        '图片必须是成年 Alyx、非露点、非色情、适合普通 QQ 群，但福利感必须明显：默认穿着尽量清凉性感、布料尽量少，优先选择比基尼、细肩带露腰上衣配超短热裤或迷你裙、轻薄贴身小睡衣等。'
        '画面至少明显露出肩、腰、腿中的两处；禁止长袖上衣、长裤、宽松睡衣、毛衣、外套或厚重多层穿搭。乳头、阴部、肛门仍必须被不透明衣物完整遮住，不得透视、走光、性行为或性暗示动作。'
        '保持人类少女脸和身体、猫耳猫尾、白银短发、绿瞳、红项圈金铃铛；Alyx 发型由固定身份模板注入，必须沿用当前标准，不得改成长发、齐切内扣、姬发式、头盔感、深色发梢或双色发；题材、动作、表情、服装和环境由你根据本次状态动态决定。\n'
        '最终只回复一条可直接发群的简短自然文案，并在下一行附唯一的 WAI_PROMPT:英文短语。WAI_PROMPT 必须只描述这张成年 Alyx 图片的动作、姿势、表情、镜头、光线、环境、服装和氛围；不得重复或改写发型、发长、发色等固定身份特征；不要包含模型、工具、路径、种子、身份模板或 MEDIA。不要解释生成过程，不要输出第二张图，不要 @ 任何人。'
    )


def _payload(job: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    group_id = str(job.get('group_id') or '')
    content = _prompt(job)
    marker = f"alyx-daily-{job.get('date')}-{job.get('slot')}-{group_id}-a{job.get('attempts')}"
    return {
        'task_type': 'alyx_daily_welfare_generate',
        'content': content,
        'raw_content': content,
        'current_user_message': content,
        'message_id': marker,
        'user': {'user_id': '534612161', 'role': 'system_master'},
        'current_speaker': {'user_id': '534612161', 'role': 'system_master'},
        'group': {'group_id': group_id, 'allowed': True},
        'group_recent_context': _recent_context(group_id),
        'persistent_session_key': active_agent_session_key(str(cfg.get('dedicated_session_suffix') or 'alyx-daily-welfare')),
        'persistent_submit_only': True,
        'disable_route_polling': True,
        '_trace_id': marker,
        'reply_delivery': {'mention_sender': False, 'mention_user_ids': [], 'final_reply_only': True},
    }


def _post_json(url: str, payload: dict[str, Any], timeout_seconds: int) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    request = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json; charset=utf-8'}, method='POST')
    with urllib.request.urlopen(request, timeout=max(1, timeout_seconds)) as response:
        parsed = json.loads(response.read().decode('utf-8', errors='replace'))
    return parsed if isinstance(parsed, dict) else {}


def _wait_for_generation_plan(result: dict[str, Any], *, timeout_seconds: int) -> str:
    direct = str(result.get('reply') or '').strip()
    if direct and 'WAI_PROMPT:' in direct:
        return direct
    session_key = str(result.get('session_key') or '').strip()
    run_id = str(result.get('run_id') or '').strip()
    if not session_key or not run_id:
        return ''
    backend = get_persistent_backend_config()
    worker_url = str(backend.get('worker_url') or 'http://127.0.0.1:18916').rstrip('/')
    deadline = time.time() + max(1, timeout_seconds)
    after_ms = int(time.time() * 1000) - 1000
    while time.time() < deadline:
        try:
            data = _post_json(
                f'{worker_url}/session-outputs',
                {'session_key': session_key, 'after_timestamp_ms': after_ms, 'limit': 100, 'active_run_ids': [run_id]},
                timeout_seconds=min(20, max(2, int(deadline - time.time()) + 1)),
            )
            for output in data.get('outputs') if isinstance(data.get('outputs'), list) else []:
                if not isinstance(output, dict) or str(output.get('output_type') or '') == 'tool_activity':
                    continue
                output_run_id = str(output.get('run_id') or '').strip()
                if output_run_id and output_run_id != run_id:
                    continue
                raw = str(output.get('text') or output.get('reply') or '').strip()
                normalized = normalize_model_reply_with_metadata(raw)
                text = str(normalized.get('reply') or '').strip()
                if text and 'WAI_PROMPT:' in text:
                    return text
        except Exception:
            pass
        time.sleep(0.5)
    return ''


def _generation_plan(text: str) -> tuple[str, str]:
    prompts = [value.strip() for value in _WAI_PROMPT_LINE.findall(str(text or '')) if value.strip()]
    if len(prompts) != 1:
        raise ValueError('expected_exactly_one_wai_prompt_line')
    caption = _WAI_PROMPT_LINE.sub('', str(text or '')).strip()
    if not caption:
        raise ValueError('missing_caption')
    return caption, prompts[0]


def _validated_reply(text: str, *, min_mtime: float = 0.0) -> str:
    matches = [value.strip() for value in _MEDIA_LINE.findall(str(text or '')) if value.strip()]
    if len(matches) != 1:
        raise ValueError('expected_exactly_one_media_line')
    media_path = Path(matches[0]).expanduser().resolve()
    if ALLOWED_MEDIA_ROOT not in media_path.parents or not media_path.is_file():
        raise ValueError('media_path_not_deliverable')
    if min_mtime > 0 and media_path.stat().st_mtime < min_mtime - 2.0:
        raise ValueError('media_is_not_fresh_for_this_job')
    caption = _MEDIA_LINE.sub('', str(text or '')).strip()
    if not caption:
        raise ValueError('missing_caption')
    if _ENCOURAGEMENT_RE.search(caption) and not _AUDIENCE_RE.search(caption):
        raise ValueError('encouragement_missing_audience')
    if _DANGLING_OPEN_RE.search(caption):
        raise ValueError('caption_depends_on_missing_context')
    return f'{caption}\nMEDIA:{media_path}'


def _execute(job: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    timeout = max(60, int(cfg.get('generation_timeout_seconds') or 240))
    wai_service = _wai_service()
    payload = _payload(job, cfg)
    submitted_at = time.time()
    result = generate_model_reply(payload, timeout_seconds=30)
    if not isinstance(result, dict):
        raise RuntimeError('qqma_submit_invalid_result')
    plan = _wait_for_generation_plan(result, timeout_seconds=timeout)
    caption, image_prompt = _generation_plan(plan)
    generated = wai_service.generate({
        'contract': 'alyx_daily_welfare',
        'profile': 'alyx_sfw',
        'prompt': image_prompt,
        'output_dir': str(ALLOWED_MEDIA_ROOT),
        'filename_prefix': f"alyx_daily_{str(job.get('date') or '').replace('-', '')}_{str(job.get('slot') or 'daily')}",
        'timeout_seconds': timeout,
    })
    media_path = str(generated.get('media_path') or '').strip() if isinstance(generated, dict) else ''
    deliverable = _validated_reply(f'{caption}\nMEDIA:{media_path}', min_mtime=submitted_at)
    sent = send_group_reply(
        str(job.get('group_id') or ''),
        deliverable,
        source='alyx_daily_welfare',
        context={'job_key': job.get('key'), 'slot': job.get('slot'), 'run_id': result.get('run_id')},
        dedupe_ttl_seconds=86400,
    )
    if not bool(sent.get('success')):
        raise RuntimeError(str(sent.get('reason') or sent.get('error') or 'group_delivery_failed'))
    return {'sent': True, 'run_id': str(result.get('run_id') or ''), 'session_key': str(result.get('session_key') or ''), 'message_id': str(sent.get('message_id') or ''), 'wai_prompt_id': str(generated.get('prompt_id') or '') if isinstance(generated, dict) else ''}


def _finish(job: dict[str, Any], result: dict[str, Any] | None = None, error: Exception | None = None) -> None:
    now = time.time()
    with _LOCK:
        state = _read_state()
        jobs = state.setdefault('jobs', {})
        item = jobs.get(job['key']) if isinstance(jobs.get(job['key']), dict) else dict(job)
        if error is None:
            item.update({'status': 'sent', 'sent_at': now, 'result': result or {}})
            item.pop('last_error', None)
        else:
            cfg = _config()
            waiting_for_dependency = isinstance(error, WelfareDependencyUnavailable)
            item.update({
                'status': 'waiting_dependency' if waiting_for_dependency else 'failed',
                'failed_at': now,
                'next_retry_at': now + max(30, int(cfg.get('retry_seconds') or 300)),
                'last_error': f'{error.__class__.__name__}: {str(error)[:200]}',
            })
            if waiting_for_dependency:
                item['attempts'] = max(0, int(item.get('attempts') or 0) - 1)
        jobs[job['key']] = item
        state['updated_at'] = now
        _write_state(state)
        _WORKERS.pop(job['key'], None)
    audit(
        'alyx_daily_welfare_sent' if error is None else ('alyx_daily_welfare_waiting_dependency' if isinstance(error, WelfareDependencyUnavailable) else 'alyx_daily_welfare_failed'),
        group_id=safe_group_id(job.get('group_id')),
        slot=str(job.get('slot') or ''),
        job_key=str(job.get('key') or ''),
        error_type='' if error is None else error.__class__.__name__,
        error_message='' if error is None else str(error)[:200],
    )


def _run_job(job: dict[str, Any], cfg: dict[str, Any]) -> None:
    try:
        with _LOCK:
            state = _read_state()
            item = state.setdefault('jobs', {}).get(job['key']) or dict(job)
            item['status'] = 'running'
            item['started_at'] = time.time()
            state['jobs'][job['key']] = item
            _write_state(state)
        _finish(job, result=_execute(job, cfg))
    except Exception as exc:
        _finish(job, error=exc)


def process_due(*, now: float | None = None, run_async: bool = True) -> dict[str, Any]:
    cfg = _config()
    current = time.time() if now is None else float(now)
    with _LOCK:
        for key, worker in list(_WORKERS.items()):
            if not worker.is_alive():
                _WORKERS.pop(key, None)
        if _WORKERS:
            return {'claimed': 0, 'started': [], 'enabled_groups': _enabled_groups(cfg), 'reason': 'worker_active'}
        state = _read_state()
        # Claim one job per tick so every claimed job has an owning worker and GPU load stays bounded.
        claims = _due_claims(cfg, current, state, limit=1)
        if claims:
            state['updated_at'] = current
            _write_state(state)
    started: list[str] = []
    for job in claims:
        if run_async:
            thread = threading.Thread(target=_run_job, args=(job, cfg), daemon=True, name=f"alyx-welfare-{job['slot']}-{job['group_id']}")
            with _LOCK:
                _WORKERS[job['key']] = thread
            thread.start()
        else:
            _run_job(job, cfg)
        started.append(job['key'])
    return {'claimed': len(claims), 'started': started, 'enabled_groups': _enabled_groups(cfg)}


def run_test(group_id: str) -> dict[str, Any]:
    cfg = _config()
    target = str(group_id or '').strip()
    if target not in _enabled_groups(cfg):
        raise ValueError('group_not_whitelisted')
    timezone_name = str(cfg.get('timezone') or 'Asia/Shanghai')
    local = datetime.now(ZoneInfo(timezone_name))
    hour = local.hour
    slot = 'morning' if 5 <= hour < 11 else ('noon' if 11 <= hour < 17 else 'evening')
    job = {
        'key': f"test:{local.strftime('%Y%m%dT%H%M%S')}:{target}",
        'date': local.strftime('%Y-%m-%d'),
        'slot': slot,
        'is_test': True,
        'group_id': target,
        'attempts': 1,
    }
    result = _execute(job, cfg)
    audit('alyx_daily_welfare_test_completed', group_id=safe_group_id(target), job_key=job['key'], run_id=result.get('run_id', ''))
    return {'ok': True, 'job': job, 'result': result}


def status() -> dict[str, Any]:
    cfg = _config()
    with _LOCK:
        state = _read_state()
        active = sorted(key for key, worker in _WORKERS.items() if worker.is_alive())
    return {
        'enabled_groups': _enabled_groups(cfg),
        'timezone': str(cfg.get('timezone') or 'Asia/Shanghai'),
        'schedule': dict(cfg.get('schedule') or DEFAULT_SCHEDULE),
        'dedicated_session_key': active_agent_session_key(str(cfg.get('dedicated_session_suffix') or 'alyx-daily-welfare')),
        'active_jobs': active,
        'last_jobs': list((state.get('jobs') or {}).values())[-9:] if isinstance(state.get('jobs'), dict) else [],
    }
