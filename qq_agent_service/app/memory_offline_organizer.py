from __future__ import annotations

import json
import re
import resource
import sqlite3
import time
from collections import Counter
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from typing import Any, Iterable

from qq_agent_service.app.config_service import get_qqmanager_memory_root, get_qqmanager_project_root
from qq_agent_service.app.user_profile_service import apply_user_impression_delta


DEFAULT_MAX_FILES = 12
DEFAULT_MAX_LINES_PER_FILE = 220
DEFAULT_MAX_RSS_MB = 256
OFFLINE_MIN_INTERVAL_SECONDS = 3600
ENTITY_RE = re.compile(r'(user_id[:=]\s*\d+|group_id[:=]\s*\d+|HHC|WOTB|Alyx|LeonYellow|铁血|军火库)', re.I)
USER_ID_RE = re.compile(r'user_id[:=]\s*(\d+)')
SYSTEM_MASTER_USER_IDS = {'534612161'}
AUDIT_LOG_LIMIT = 500
DREAM_QUALITY_MODEL = 'gpt-5.4-mini'
DREAM_QUALITY_ENGINE = 'deterministic_quality_scoring_v1'
DREAM_QUALITY_POLICY = 'non_main_llm_default_gpt_5_4_mini_when_llm_enabled'


@dataclass
class ResourceEnvelope:
    expected_input: str = 'recent memory/*.md daily notes only'
    expected_output: str = 'compact JSON report, L3 SQLite graph, JSONL review queue'
    max_rss_mb: int = DEFAULT_MAX_RSS_MB
    max_files: int = DEFAULT_MAX_FILES
    max_lines_per_file: int = DEFAULT_MAX_LINES_PER_FILE
    concurrency: int = 1
    spill_location: str = ''
    stop_condition: str = 'stop before reading next line when rss exceeds max_rss_mb'


def offline_report_path() -> Path:
    return get_qqmanager_project_root() / 'reports' / 'qqma_memory_offline_report.json'


def review_queue_path() -> Path:
    return get_qqmanager_project_root() / 'reports' / 'qqma_memory_candidate_review.jsonl'


def review_audit_path() -> Path:
    return get_qqmanager_project_root() / 'reports' / 'qqma_memory_review_audit.jsonl'


def graph_db_path() -> Path:
    return get_qqmanager_memory_root() / 'indexes' / 'memory_l3.sqlite3'


def state_path() -> Path:
    return get_qqmanager_memory_root() / 'indexes' / 'memory_offline_state.json'


def _rss_mb() -> float:
    return float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) / 1024.0


def _iter_daily_files(root: Path, max_files: int) -> list[Path]:
    files = sorted(root.glob('20??-??-??.md'), key=lambda p: p.name, reverse=True)
    return files[:max(0, int(max_files))]


def _iter_lines(path: Path, max_lines: int) -> Iterable[tuple[int, str]]:
    with path.open('r', encoding='utf-8', errors='replace') as handle:
        for idx, line in enumerate(handle, start=1):
            if idx > max_lines:
                break
            text = ' '.join(line.strip().split())
            if text:
                yield idx, text


def _candidate_id(prefix: str, text: str) -> str:
    return f'{prefix}_{sha256(str(text or "").encode("utf-8")).hexdigest()[:16]}'


def _infer_user_id(text: str) -> str:
    user_match = USER_ID_RE.search(text)
    if user_match:
        return user_match.group(1)
    if 'LeonYellow' in text or '主人' in text:
        return '534612161'
    return ''


def _extractive_summary(text: str) -> str:
    value = re.sub(r'\s+', ' ', str(text or '').strip())
    value = re.sub(r'^-\s*\d{2}:\d{2}\s+\w+:\s*', '', value)
    value = re.sub(r'^-\s*\d{4}-\d{2}-\d{2}[^：:]{0,24}[：:]\s*', '', value)
    return value[:120]


def _importance_score(text: str) -> int:
    value = str(text or '')
    score = 35
    for token, weight in (
        ('主人', 18),
        ('LeonYellow', 18),
        ('偏好', 14),
        ('不喜欢', 14),
        ('避免', 12),
        ('必须', 12),
        ('授权', 10),
        ('批准', 10),
        ('修复', 8),
        ('验证', 6),
        ('WOTB', 6),
        ('铁血', 6),
        ('军火库', 6),
    ):
        if token in value:
            score += weight
    return max(1, min(100, score))


def _temporal_decay(source: str, *, now: float | None = None) -> dict[str, Any]:
    match = re.search(r'20\d{2}-\d{2}-\d{2}', str(source or ''))
    if not match:
        return {'date': '', 'age_days': 0, 'weight': 1.0}
    try:
        dt = datetime.strptime(match.group(0), '%Y-%m-%d').replace(tzinfo=timezone.utc)
        current = datetime.fromtimestamp(time.time() if now is None else float(now), tz=timezone.utc)
        age_days = max(0, int((current - dt).total_seconds() // 86400))
    except Exception:
        return {'date': match.group(0), 'age_days': 0, 'weight': 1.0}
    if age_days <= 7:
        weight = 1.0
    elif age_days <= 30:
        weight = 0.82
    elif age_days <= 90:
        weight = 0.64
    else:
        weight = 0.48
    return {'date': match.group(0), 'age_days': age_days, 'weight': weight}


def _quality_score(text: str, source: str) -> float:
    importance = _importance_score(text) / 100.0
    decay = float(_temporal_decay(source).get('weight', 1.0) or 1.0)
    length_fit = min(1.0, max(0.1, len(str(text or '')) / 120.0))
    evidence_bonus = 0.08 if re.search(r'(验证|通过|health OK|测试|source|path|主路径)', str(text or ''), re.I) else 0.0
    return round(min(1.0, importance * 0.52 + decay * 0.24 + length_fit * 0.16 + evidence_bonus), 4)


def _candidate_quality_contract(text: str, source: str) -> dict[str, Any]:
    text_hash = sha256(str(text or '').encode('utf-8')).hexdigest()[:16]
    return {
        'summary': _extractive_summary(text),
        'importance': _importance_score(text),
        'temporal_decay': _temporal_decay(source),
        'quality_score': _quality_score(text, source),
        'merge_key': text_hash,
        'duplicate_count': 1,
        'quality_engine': DREAM_QUALITY_ENGINE,
        'llm_policy': DREAM_QUALITY_POLICY,
        'llm_default_model': DREAM_QUALITY_MODEL,
    }


def _profile_candidate(text: str, source: str) -> dict[str, Any] | None:
    lowered = text.lower()
    if not any(token in text for token in ('偏好', '喜欢', '不喜欢', '关注', '避免', '主人', '必须', '授权', '批准')) and 'prefer' not in lowered:
        return None
    return {
        'candidate_id': _candidate_id('profile', text),
        'candidate_type': 'profile_item',
        'status': 'pending_review',
        'user_id': _infer_user_id(text),
        'source': source,
        'text': text[:180],
        'confidence': 0.55,
        'inject_policy': 'manual_or_rule_approved_writeback_only',
        **_candidate_quality_contract(text, source),
    }


def _l3_candidates(text: str, source: str) -> list[dict[str, Any]]:
    entities = [match.group(0) for match in ENTITY_RE.finditer(text)]
    normalized: list[str] = []
    seen = set()
    for entity in entities:
        value = ' '.join(str(entity or '').split())[:64]
        key = value.lower()
        if key and key not in seen:
            seen.add(key)
            normalized.append(value)
    if len(normalized) < 2:
        return []
    evidence = text[:180]
    return [{
        'candidate_id': _candidate_id('l3', '|'.join(normalized) + evidence),
        'candidate_type': 'entity_relation_event',
        'entities': normalized[:6],
        'relation_hint': 'co_mentioned_in_memory_line',
        'source': source,
        'evidence_text': evidence,
        'inject_policy': 'candidate_evidence_only_not_profile_override',
        **_candidate_quality_contract(text, source),
    }]


def _connect_graph(path: Path | None = None) -> sqlite3.Connection:
    db_path = path or graph_db_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    con.execute('CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)')
    con.execute('CREATE TABLE IF NOT EXISTS nodes (entity TEXT PRIMARY KEY, kind TEXT NOT NULL, updated_at_ms INTEGER NOT NULL)')
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS edges (
            left_entity TEXT NOT NULL,
            right_entity TEXT NOT NULL,
            relation TEXT NOT NULL,
            evidence_count INTEGER NOT NULL,
            latest_source TEXT NOT NULL,
            latest_evidence TEXT NOT NULL,
            updated_at_ms INTEGER NOT NULL,
            PRIMARY KEY (left_entity, right_entity, relation)
        )
        '''
    )
    con.execute(
        '''
        CREATE TABLE IF NOT EXISTS events (
            candidate_id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            evidence_text TEXT NOT NULL,
            entities_json TEXT NOT NULL,
            updated_at_ms INTEGER NOT NULL
        )
        '''
    )
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('schema_version', 'memory_l3_graph_v1'))
    con.execute('INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)', ('owner', 'MemoryCoordinator'))
    return con


def _node_kind(entity: str) -> str:
    value = str(entity or '').lower()
    if value.startswith('user_id'):
        return 'user'
    if value.startswith('group_id'):
        return 'group'
    return 'topic'


def _upsert_graph(candidates: list[dict[str, Any]], path: Path | None = None) -> dict[str, Any]:
    con = _connect_graph(path)
    now_ms = int(time.time() * 1000)
    event_count = 0
    edge_count = 0
    try:
        for candidate in candidates:
            entities = [str(x or '').strip()[:64] for x in list(candidate.get('entities') or []) if str(x or '').strip()]
            if len(entities) < 2:
                continue
            for entity in entities:
                con.execute(
                    'INSERT OR REPLACE INTO nodes(entity, kind, updated_at_ms) VALUES (?, ?, ?)',
                    (entity, _node_kind(entity), now_ms),
                )
            con.execute(
                '''
                INSERT OR REPLACE INTO events(candidate_id, source, evidence_text, entities_json, updated_at_ms)
                VALUES (?, ?, ?, ?, ?)
                ''',
                (
                    str(candidate.get('candidate_id') or _candidate_id('l3', str(candidate))),
                    str(candidate.get('source') or ''),
                    str(candidate.get('evidence_text') or '')[:240],
                    json.dumps(entities, ensure_ascii=False, separators=(',', ':')),
                    now_ms,
                ),
            )
            event_count += 1
            relation = str(candidate.get('relation_hint') or 'co_mentioned_in_memory_line')[:80]
            for idx, left in enumerate(entities):
                for right in entities[idx + 1:]:
                    a, b = sorted([left, right], key=lambda x: x.lower())
                    existing = con.execute(
                        'SELECT evidence_count FROM edges WHERE left_entity=? AND right_entity=? AND relation=?',
                        (a, b, relation),
                    ).fetchone()
                    con.execute(
                        '''
                        INSERT OR REPLACE INTO edges
                        (left_entity, right_entity, relation, evidence_count, latest_source, latest_evidence, updated_at_ms)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        ''',
                        (
                            a,
                            b,
                            relation,
                            int(existing['evidence_count'] if existing else 0) + 1,
                            str(candidate.get('source') or ''),
                            str(candidate.get('evidence_text') or '')[:240],
                            now_ms,
                        ),
                    )
                    edge_count += 1
        con.commit()
        nodes = con.execute('SELECT COUNT(*) AS c FROM nodes').fetchone()
        edges = con.execute('SELECT COUNT(*) AS c FROM edges').fetchone()
        events = con.execute('SELECT COUNT(*) AS c FROM events').fetchone()
        return {
            'ok': True,
            'path': str(path or graph_db_path()),
            'nodes': int(nodes['c'] if nodes else 0),
            'edges': int(edges['c'] if edges else 0),
            'events': int(events['c'] if events else 0),
            'upserted_events': event_count,
            'upserted_edge_mentions': edge_count,
        }
    finally:
        con.close()


def _read_review_queue(path: Path | None = None) -> dict[str, dict[str, Any]]:
    queue_path = path or review_queue_path()
    out: dict[str, dict[str, Any]] = {}
    try:
        for line in queue_path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            if isinstance(item, dict) and str(item.get('candidate_id') or '').strip():
                out[str(item['candidate_id'])] = item
    except FileNotFoundError:
        return {}
    except Exception:
        return out
    return out


def _write_review_queue(candidates: list[dict[str, Any]], path: Path | None = None) -> dict[str, Any]:
    queue_path = path or review_queue_path()
    existing = _read_review_queue(queue_path)
    for candidate in candidates:
        cid = str(candidate.get('candidate_id') or '').strip()
        if not cid:
            continue
        prior = existing.get(cid, {})
        merged = dict(candidate)
        merged['status'] = str(prior.get('status') or candidate.get('status') or 'pending_review')
        for key in ('reviewed_at_ms', 'reviewer', 'review_reason', 'applied_at_ms', 'apply_result'):
            if key in prior:
                merged[key] = prior[key]
        existing[cid] = merged
    rows = sorted(existing.values(), key=lambda item: str(item.get('candidate_id') or ''))[-240:]
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.write_text('\n'.join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in rows) + ('\n' if rows else ''), encoding='utf-8')
    return {
        'path': str(queue_path),
        'total': len(rows),
        'pending': sum(1 for item in rows if str(item.get('status') or '') == 'pending_review'),
        'approved': sum(1 for item in rows if str(item.get('status') or '') == 'approved'),
        'applied': sum(1 for item in rows if str(item.get('status') or '') == 'applied'),
    }


def _append_review_audit(event: dict[str, Any], path: Path | None = None) -> dict[str, Any]:
    audit_path = path or review_audit_path()
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    rows: list[str] = []
    try:
        rows = audit_path.read_text(encoding='utf-8').splitlines()
    except FileNotFoundError:
        rows = []
    row = dict(event)
    row['at_ms'] = int(row.get('at_ms') or time.time() * 1000)
    rows.append(json.dumps(row, ensure_ascii=False, sort_keys=True))
    audit_path.write_text('\n'.join(rows[-AUDIT_LOG_LIMIT:]) + '\n', encoding='utf-8')
    return {'path': str(audit_path), 'events': min(len(rows), AUDIT_LOG_LIMIT)}


def _authorized_reviewer(actor_user_id: str) -> bool:
    return str(actor_user_id or '').strip() in SYSTEM_MASTER_USER_IDS


def list_review_candidates(
    *,
    status: str = '',
    limit: int = 80,
    path: Path | None = None,
) -> dict[str, Any]:
    queue_path = path or review_queue_path()
    queue = _read_review_queue(queue_path)
    status_filter = str(status or '').strip()
    rows = [
        item for item in queue.values()
        if not status_filter or str(item.get('status') or '') == status_filter
    ]
    rows.sort(key=lambda item: str(item.get('candidate_id') or ''))
    return {
        'owner': 'DreamOfflineOrganizer',
        'path': str(queue_path),
        'total': len(queue),
        'returned': len(rows[:max(0, int(limit or 0))]),
        'candidates': rows[:max(0, int(limit or 0))],
    }


def review_candidates(
    *,
    candidate_ids: list[str],
    action: str,
    actor_user_id: str,
    reason: str = '',
    path: Path | None = None,
) -> dict[str, Any]:
    if not _authorized_reviewer(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_reviewer', 'updated': 0}
    action_value = str(action or '').strip()
    if action_value not in {'approve', 'reject'}:
        return {'ok': False, 'reason': 'unsupported_review_action', 'updated': 0}
    queue_path = path or review_queue_path()
    queue = _read_review_queue(queue_path)
    wanted = {str(cid or '').strip() for cid in candidate_ids if str(cid or '').strip()}
    now_ms = int(time.time() * 1000)
    updated = 0
    previous: list[dict[str, Any]] = []
    for cid in wanted:
        item = queue.get(cid)
        if not item:
            continue
        previous.append(dict(item))
        item['status'] = 'approved' if action_value == 'approve' else 'rejected'
        item['reviewed_at_ms'] = now_ms
        item['reviewer'] = str(actor_user_id)
        item['review_reason'] = str(reason or action_value)[:240]
        updated += 1
    rows = sorted(queue.values(), key=lambda value: str(value.get('candidate_id') or ''))[-240:]
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.write_text('\n'.join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in rows) + ('\n' if rows else ''), encoding='utf-8')
    audit = _append_review_audit({
        'event': 'review_candidates',
        'actor_user_id': str(actor_user_id),
        'action': action_value,
        'candidate_ids': sorted(wanted),
        'updated': updated,
        'previous': previous,
        'queue_path': str(queue_path),
    })
    return {'ok': True, 'path': str(queue_path), 'updated': updated, 'audit': audit}


def rollback_review_event(
    *,
    audit_event_index: int = -1,
    actor_user_id: str,
    path: Path | None = None,
    audit_path: Path | None = None,
) -> dict[str, Any]:
    if not _authorized_reviewer(actor_user_id):
        return {'ok': False, 'reason': 'unauthorized_reviewer', 'restored': 0}
    target_audit = audit_path or review_audit_path()
    try:
        rows = [json.loads(line) for line in target_audit.read_text(encoding='utf-8').splitlines() if line.strip()]
    except Exception:
        return {'ok': False, 'reason': 'audit_unavailable', 'restored': 0}
    if not rows:
        return {'ok': False, 'reason': 'empty_audit', 'restored': 0}
    index = audit_event_index if audit_event_index >= 0 else len(rows) + audit_event_index
    if index < 0 or index >= len(rows):
        return {'ok': False, 'reason': 'audit_index_out_of_range', 'restored': 0}
    event = rows[index]
    previous = event.get('previous') if isinstance(event.get('previous'), list) else []
    queue_path = path or review_queue_path()
    queue = _read_review_queue(queue_path)
    restored = 0
    for item in previous:
        if not isinstance(item, dict):
            continue
        cid = str(item.get('candidate_id') or '').strip()
        if not cid:
            continue
        queue[cid] = item
        restored += 1
    rows_out = sorted(queue.values(), key=lambda value: str(value.get('candidate_id') or ''))[-240:]
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.write_text('\n'.join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in rows_out) + ('\n' if rows_out else ''), encoding='utf-8')
    audit = _append_review_audit({
        'event': 'rollback_review_event',
        'actor_user_id': str(actor_user_id),
        'source_audit_index': index,
        'restored': restored,
        'queue_path': str(queue_path),
    }, path=target_audit)
    return {'ok': True, 'restored': restored, 'audit': audit}


def build_report(memory_root: Path, output: Path, envelope: ResourceEnvelope) -> dict[str, Any]:
    if not envelope.spill_location:
        envelope.spill_location = str(output)
    files = _iter_daily_files(memory_root, envelope.max_files)
    duplicate_counter: Counter[str] = Counter()
    profile_candidates: list[dict[str, Any]] = []
    l3_candidates: list[dict[str, Any]] = []
    stopped = ''
    scanned_lines = 0
    baseline_rss_mb = _rss_mb()
    for path in files:
        for lineno, text in _iter_lines(path, envelope.max_lines_per_file):
            current_rss_mb = _rss_mb()
            if scanned_lines > 0 and current_rss_mb > envelope.max_rss_mb and current_rss_mb - baseline_rss_mb > 8:
                stopped = 'BLOCKED_MEMORY_BOUNDARY'
                break
            scanned_lines += 1
            text_hash = sha256(text.encode('utf-8')).hexdigest()[:16]
            duplicate_counter[text_hash] += 1
            source = f'{path}:{lineno}'
            profile = _profile_candidate(text, source)
            if profile and len(profile_candidates) < 40:
                profile_candidates.append(profile)
            if len(l3_candidates) < 60:
                l3_candidates.extend(_l3_candidates(text, source))
            if len(profile_candidates) >= 40 and len(l3_candidates) >= 60:
                stopped = 'candidate_limit_reached'
                break
        if stopped:
            break
    for candidate in [*profile_candidates, *l3_candidates]:
        merge_key = str(candidate.get('merge_key') or '')
        if merge_key:
            candidate['duplicate_count'] = int(duplicate_counter.get(merge_key, 1) or 1)
    graph_status = _upsert_graph(l3_candidates)
    review_status = _write_review_queue(profile_candidates)
    report = {
        'owner': 'DreamOfflineOrganizer',
        'schema_version': 'qqma_memory_offline_report_v2',
        'resource_envelope': asdict(envelope),
        'quality_enhancement': {
            'engine': DREAM_QUALITY_ENGINE,
            'llm_policy': DREAM_QUALITY_POLICY,
            'llm_default_model': DREAM_QUALITY_MODEL,
            'features': ['extractive_summary', 'importance_score', 'temporal_decay', 'duplicate_count', 'merge_key', 'quality_score'],
            'baseline_rss_mb': round(baseline_rss_mb, 2),
        },
        'status': stopped or 'complete',
        'memory_root': str(memory_root),
        'files_scanned': len(files),
        'lines_scanned': scanned_lines,
        'duplicate_text_hashes': [key for key, count in duplicate_counter.items() if count > 1][:40],
        'profile_item_candidates': profile_candidates,
        'l3_graph_candidates': l3_candidates,
        'l3_graph_status': graph_status,
        'profile_candidate_review_status': review_status,
        'hot_path_policy': 'not_prompt_fact_source',
        'writeback_policy': 'profile_items[] writeback only after approved review candidate',
        'updated_at_ms': int(time.time() * 1000),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return report


def apply_approved_profile_candidates(path: Path | None = None) -> dict[str, Any]:
    queue_path = path or review_queue_path()
    queue = _read_review_queue(queue_path)
    applied = 0
    skipped = 0
    for cid, item in list(queue.items()):
        if str(item.get('status') or '') != 'approved':
            continue
        uid = str(item.get('user_id') or '').strip()
        text = str(item.get('text') or '').strip()
        if not uid or not text:
            item['status'] = 'rejected'
            item['review_reason'] = 'missing_user_id_or_text'
            skipped += 1
            continue
        result = apply_user_impression_delta(
            uid,
            {
                'confidence': float(item.get('confidence', 0.55) or 0.55),
                'reason': 'approved_offline_memory_candidate',
                'profile_ops': [{'op': 'add', 'category': 'memory_preference', 'text': text}],
            },
            message_id=cid,
            source='dream_offline_approved_candidate',
        )
        item['status'] = 'applied' if result.get('updated') else 'apply_skipped'
        item['applied_at_ms'] = int(time.time() * 1000)
        item['apply_result'] = result
        applied += 1 if result.get('updated') else 0
    rows = sorted(queue.values(), key=lambda value: str(value.get('candidate_id') or ''))[-240:]
    queue_path.parent.mkdir(parents=True, exist_ok=True)
    queue_path.write_text('\n'.join(json.dumps(item, ensure_ascii=False, sort_keys=True) for item in rows) + ('\n' if rows else ''), encoding='utf-8')
    result = {'path': str(queue_path), 'applied': applied, 'skipped': skipped, 'total': len(rows)}
    if applied or skipped:
        result['audit'] = _append_review_audit({'event': 'apply_approved_profile_candidates', **result})
    return result


def run_once(*, force: bool = False, now: float | None = None) -> dict[str, Any]:
    current = int((time.time() if now is None else float(now)) * 1000)
    state_file = state_path()
    try:
        state = json.loads(state_file.read_text(encoding='utf-8')) if state_file.exists() else {}
        if not isinstance(state, dict):
            state = {}
    except Exception:
        state = {}
    last_run = int(state.get('last_run_at_ms', 0) or 0)
    due = force or not last_run or current - last_run >= OFFLINE_MIN_INTERVAL_SECONDS * 1000
    if not due:
        return {'ok': True, 'status': 'skipped_not_due', 'last_run_at_ms': last_run}
    envelope = ResourceEnvelope(spill_location=str(offline_report_path()))
    report = build_report(get_qqmanager_memory_root(), offline_report_path(), envelope)
    applied = apply_approved_profile_candidates()
    state = {
        'owner': 'DreamOfflineOrganizer',
        'status': report.get('status'),
        'last_run_at_ms': current,
        'report_path': str(offline_report_path()),
        'graph_path': str(graph_db_path()),
        'review_queue_path': str(review_queue_path()),
        'profile_candidates': len(report.get('profile_item_candidates') or []),
        'l3_candidates': len(report.get('l3_graph_candidates') or []),
        'review_status': report.get('profile_candidate_review_status') or {},
        'graph_status': report.get('l3_graph_status') or {},
        'approved_writeback': applied,
    }
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + '\n', encoding='utf-8')
    return {'ok': True, **state}


def read_status() -> dict[str, Any]:
    report_path = offline_report_path()
    report: dict[str, Any] = {}
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
        if not isinstance(report, dict):
            report = {}
    except Exception:
        report = {}
    review = _read_review_queue()
    graph = graph_status()
    status = str(report.get('status') or 'not_run')
    return {
        'owner': 'DreamOfflineOrganizer',
        'source_layer': 'L3-prep',
        'status': status,
        'report_path': str(report_path) if report_path.exists() else '',
        'resource_policy': 'single_worker_rss_bounded_not_hot_path',
        'inject_policy': 'not_prompt_fact_source',
        'profile_candidates': len(report.get('profile_item_candidates') or []),
        'review_queue_path': str(review_queue_path()) if review else '',
        'review_pending': sum(1 for item in review.values() if str(item.get('status') or '') == 'pending_review'),
        'approved_writeback_ready': sum(1 for item in review.values() if str(item.get('status') or '') == 'approved'),
        'l3_graph': graph,
    }


def graph_status() -> dict[str, Any]:
    path = graph_db_path()
    if not path.exists():
        return {'owner': 'MemoryCoordinator', 'source_layer': 'L3', 'status': 'not_ready', 'path': '', 'nodes': 0, 'edges': 0, 'events': 0, 'inject_policy': 'candidate_evidence_only_not_profile_override'}
    con = _connect_graph(path)
    try:
        nodes = con.execute('SELECT COUNT(*) AS c FROM nodes').fetchone()
        edges = con.execute('SELECT COUNT(*) AS c FROM edges').fetchone()
        events = con.execute('SELECT COUNT(*) AS c FROM events').fetchone()
        edge_count = int(edges['c'] if edges else 0)
        return {
            'owner': 'MemoryCoordinator',
            'source_layer': 'L3',
            'status': 'ready' if edge_count else 'not_ready',
            'path': str(path),
            'nodes': int(nodes['c'] if nodes else 0),
            'edges': edge_count,
            'events': int(events['c'] if events else 0),
            'inject_policy': 'candidate_evidence_only_not_profile_override',
        }
    finally:
        con.close()


def graph_upsert_entity(*, entity: str, kind: str = 'topic', path: Path | None = None) -> dict[str, Any]:
    value = ' '.join(str(entity or '').split())[:64]
    if not value:
        return {'ok': False, 'reason': 'missing_entity'}
    con = _connect_graph(path)
    try:
        con.execute(
            'INSERT OR REPLACE INTO nodes(entity, kind, updated_at_ms) VALUES (?, ?, ?)',
            (value, str(kind or _node_kind(value))[:32], int(time.time() * 1000)),
        )
        con.commit()
        return {'ok': True, 'entity': value, 'kind': str(kind or _node_kind(value))[:32], 'path': str(path or graph_db_path())}
    finally:
        con.close()


def graph_upsert_relation(
    *,
    left_entity: str,
    right_entity: str,
    relation: str,
    evidence_text: str = '',
    source: str = 'memory_tool_api',
    path: Path | None = None,
) -> dict[str, Any]:
    left = ' '.join(str(left_entity or '').split())[:64]
    right = ' '.join(str(right_entity or '').split())[:64]
    rel = str(relation or 'related_to')[:80]
    if not left or not right:
        return {'ok': False, 'reason': 'missing_relation_entity'}
    candidate = {
        'candidate_id': _candidate_id('l3_manual', f'{left}|{right}|{rel}|{evidence_text}'),
        'entities': [left, right],
        'relation_hint': rel,
        'source': source,
        'evidence_text': str(evidence_text or '')[:240],
    }
    return _upsert_graph([candidate], path=path)


def graph_delete_entity(*, entity: str, path: Path | None = None) -> dict[str, Any]:
    value = ' '.join(str(entity or '').split())[:64]
    if not value:
        return {'ok': False, 'reason': 'missing_entity', 'deleted': 0}
    con = _connect_graph(path)
    try:
        edge_cur = con.execute('DELETE FROM edges WHERE left_entity=? OR right_entity=?', (value, value))
        node_cur = con.execute('DELETE FROM nodes WHERE entity=?', (value,))
        con.commit()
        return {'ok': True, 'deleted_nodes': int(node_cur.rowcount or 0), 'deleted_edges': int(edge_cur.rowcount or 0)}
    finally:
        con.close()


def graph_neighbors(*, entity: str, limit: int = 12, path: Path | None = None) -> dict[str, Any]:
    value = ' '.join(str(entity or '').split())[:64]
    if not value:
        return {'ok': False, 'reason': 'missing_entity', 'neighbors': []}
    con = _connect_graph(path)
    try:
        rows = con.execute(
            '''
            SELECT left_entity, right_entity, relation, evidence_count, latest_source, latest_evidence, updated_at_ms
            FROM edges
            WHERE left_entity=? OR right_entity=?
            ORDER BY evidence_count DESC, updated_at_ms DESC
            LIMIT ?
            ''',
            (value, value, max(0, int(limit or 0))),
        ).fetchall()
        neighbors = []
        for row in rows:
            other = str(row['right_entity'] if row['left_entity'] == value else row['left_entity'])
            neighbors.append({
                'entity': other,
                'relation': str(row['relation'] or ''),
                'evidence_count': int(row['evidence_count'] or 0),
                'source': str(row['latest_source'] or ''),
                'evidence_text': str(row['latest_evidence'] or '')[:160],
                'updated_at_ms': int(row['updated_at_ms'] or 0),
            })
        return {'ok': True, 'entity': value, 'neighbors': neighbors, 'path': str(path or graph_db_path())}
    finally:
        con.close()


def graph_timeline(*, entity: str = '', limit: int = 20, path: Path | None = None) -> dict[str, Any]:
    value = ' '.join(str(entity or '').split())[:64]
    con = _connect_graph(path)
    try:
        if value:
            rows = con.execute(
                '''
                SELECT candidate_id, source, evidence_text, entities_json, updated_at_ms
                FROM events
                WHERE entities_json LIKE ?
                ORDER BY updated_at_ms DESC
                LIMIT ?
                ''',
                (f'%{value}%', max(0, int(limit or 0))),
            ).fetchall()
        else:
            rows = con.execute(
                '''
                SELECT candidate_id, source, evidence_text, entities_json, updated_at_ms
                FROM events
                ORDER BY updated_at_ms DESC
                LIMIT ?
                ''',
                (max(0, int(limit or 0)),),
            ).fetchall()
        events = []
        for row in rows:
            try:
                entities = json.loads(str(row['entities_json'] or '[]'))
            except Exception:
                entities = []
            events.append({
                'candidate_id': str(row['candidate_id'] or ''),
                'source': str(row['source'] or ''),
                'evidence_text': str(row['evidence_text'] or '')[:180],
                'entities': entities if isinstance(entities, list) else [],
                'updated_at_ms': int(row['updated_at_ms'] or 0),
            })
        return {'ok': True, 'entity': value, 'events': events, 'path': str(path or graph_db_path())}
    finally:
        con.close()


def query_l3_candidates(query_text: str, *, limit: int = 4) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    status = graph_status()
    audit = {**status, 'candidate_limit': max(0, int(limit or 0)), 'injected_candidates': 0}
    if status.get('status') != 'ready':
        return [], audit
    query_entities = [match.group(0) for match in ENTITY_RE.finditer(str(query_text or ''))]
    con = _connect_graph()
    try:
        rows = []
        if query_entities:
            clauses = ' OR '.join('(left_entity=? OR right_entity=?)' for _ in query_entities)
            params: list[str] = []
            for entity in query_entities:
                params.extend([entity, entity])
            rows = con.execute(
                f'''
                SELECT left_entity, right_entity, relation, evidence_count, latest_source, latest_evidence
                FROM edges WHERE {clauses}
                ORDER BY evidence_count DESC, updated_at_ms DESC
                LIMIT ?
                ''',
                [*params, max(0, int(limit or 0))],
            ).fetchall()
        if not rows:
            rows = con.execute(
                '''
                SELECT left_entity, right_entity, relation, evidence_count, latest_source, latest_evidence
                FROM edges
                ORDER BY updated_at_ms DESC, evidence_count DESC
                LIMIT ?
                ''',
                (max(0, int(limit or 0)),),
            ).fetchall()
        out = [
            {
                'source_layer': 'L3',
                'left_entity': str(row['left_entity'] or ''),
                'right_entity': str(row['right_entity'] or ''),
                'relation': str(row['relation'] or ''),
                'evidence_count': int(row['evidence_count'] or 0),
                'source': str(row['latest_source'] or ''),
                'evidence_text': str(row['latest_evidence'] or '')[:160],
                'inject_policy': 'candidate_evidence_only_not_profile_override',
            }
            for row in rows
        ]
        audit['injected_candidates'] = len(out)
        return out, audit
    finally:
        con.close()
