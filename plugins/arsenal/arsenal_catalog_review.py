"""Review a completed Windows shop scan without reacquiring its desktop lease."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path
from typing import Any, Callable

from PIL import Image

from plugins.arsenal import arsenal_catalog, arsenal_catalog_update_runner as runner
from plugins.arsenal import arsenal_catalog_update_recording as recording
from plugins.arsenal import arsenal_session_lifecycle

RAW_FRAME = re.compile(r'raw_observation_\d{8}T\d{6,12}Z\.png')
STORE_PAGES = {'shop_page', 'product_detail_page'}
STORE_BOUNDARIES = {'category_complete', 'category_unavailable', 'catalog_complete', 'discover_category'}
MODEL = {'provider': 'codex', 'model': 'gpt-6.1-terra', 'reasoningEffort': 'medium'}


def _read_object(path: Path) -> dict:
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('catalog_review_invalid_evidence')
    return value


def shop_frames(paths: dict[str, Path], run_id: str) -> list[Path]:
    """Keep every raw frame between the commercial entry and exit, including detail views."""
    folder = paths['store_scans'].resolve()
    first: str | None = None
    last: str | None = None
    previous: str | None = None
    referenced = set()
    for event_path in sorted(paths['command_history'].glob('*.json')):
        event = _read_object(event_path)
        result = event.get('result') or {}
        if result.get('run_id') != run_id or result.get('ok') is not True:
            continue
        action = (event.get('command') or {}).get('action')
        if action == 'logout_account':
            break
        declaration = event.get('model_declaration') or {}
        page = declaration.get('page_type') or declaration.get('target_type')
        discovery_open = declaration.get('action') == 'discover_category' and declaration.get('stage') == 'open'
        images = (result.get('_openclaw_tool_result_bridge') or {}).get('images') or []
        current = None
        if images:
            grid = Path(images[0]['path'])
            if grid.parent.resolve() != folder:
                raise ValueError('catalog_review_foreign_frame')
            name = grid.name.replace('_qqma_grid.png', '.png')
            if RAW_FRAME.fullmatch(name):
                current = name
                referenced.add(name)
        if page in STORE_PAGES or discovery_open or action in STORE_BOUNDARIES:
            # The declaration describes the frame before the action. Boundary
            # actions reuse that image; a click or scroll may capture a new one.
            boundary = (current or previous) if action in STORE_BOUNDARIES else previous
            if boundary:
                first = first or boundary
                last = current or boundary
        if result.get('status') == 'catalog_applied_awaiting_logout':
            break
        previous = current or previous
    if not first or not last or last < first:
        raise ValueError('catalog_review_shop_bounds_missing')
    frames = sorted(path for path in folder.iterdir()
                    if RAW_FRAME.fullmatch(path.name) and first <= path.name <= last)
    existing = {frame.name for frame in frames}
    referenced.update(path.with_suffix('.png').name for path in folder.glob('raw_observation_*.json'))
    if not {name for name in referenced if RAW_FRAME.fullmatch(name) and first <= name <= last} <= existing:
        raise ValueError('catalog_review_frame_missing')
    if any(frame.resolve().parent != folder or not frame.is_file() for frame in frames):
        raise ValueError('catalog_review_foreign_frame')
    return frames


def _completed_scan(paths: dict[str, Path], run_id: str) -> tuple[set[str], str]:
    lifecycle = arsenal_session_lifecycle.load_record(run_id)
    final_apply = _read_object(paths['final_apply'])
    state = _read_object(paths['scan_state'])
    categories = set(runner._scan_categories(state))
    if (lifecycle.get('state') != 'COMPLETE' or not (lifecycle.get('lease') or {}).get('released_at')
            or final_apply.get('ok') is not True or final_apply.get('run_id') != run_id
            or not categories.issubset(state.get('completed_categories') or [])
            or state.get('pending_discovered_category')
            or (state.get('rail_discovery_required') and not state.get('rail_discovery_complete'))):
        raise ValueError('catalog_review_scan_not_complete')
    unavailable = {item['source_category'] for item in state.get('unavailable_categories') or []}
    account = _read_object(paths['dispatch']).get('wotb_account') or {}
    server = str(account.get('server') or '').lower().strip()
    if not server:
        raise ValueError('catalog_review_missing_server')
    return categories - unavailable, server


def _review_candidates(payload: dict, run_id: str, categories: set[str], server: str) -> list[dict]:
    scan = payload.get('last_recording_product_run') or {}
    if scan.get('run_id') != run_id:
        raise ValueError('catalog_review_scan_superseded')
    unobserved = set(scan.get('retained_unobserved_skus') or [])
    return [{**{key: row[key] for key in ('sku', 'name', 'usd_price', 'family_label') if key in row},
             'category': recording.product_source_category(row)}
            for row in payload['products']
            if row.get('sku') in unobserved and recording.product_source_category(row) in categories
            and row.get('source') == 'qqma_recording_product'
            and server in (row.get('server_scope') or [])
            and arsenal_catalog.product_is_available(row)]


def _certified_decisions(output: str, candidates: list[dict], categories: set[str],
                         frame_count: int) -> tuple[list[str], list[dict]]:
    text = output.strip()
    if text.startswith('```'):
        text = re.sub(r'^\x60\x60\x60(?:json)?\s*|\s*\x60\x60\x60$', '', text, flags=re.I)
    result = json.loads(text)
    if not isinstance(result, dict) or result.get('reviewed_frames') != frame_count:
        raise ValueError('catalog_review_frame_count_mismatch')
    covered = result.get('fully_covered_categories')
    removals = result.get('delist')
    if (not isinstance(covered, list) or not all(isinstance(key, str) and key in categories for key in covered)
            or not isinstance(removals, list)):
        raise ValueError('catalog_review_invalid_decisions')
    allowed = {row['sku']: row['category'] for row in candidates}
    seen = set()
    for row in removals:
        if not isinstance(row, dict):
            raise ValueError('catalog_review_invalid_decisions')
        sku = row.get('sku')
        frames = row.get('frames')
        reason = row.get('reason')
        if (not isinstance(sku, str) or sku in seen or allowed.get(sku) not in covered
                or not isinstance(reason, str) or not reason.strip()
                or not isinstance(frames, list) or not frames
                or any(type(index) is not int or not 1 <= index <= frame_count for index in frames)):
            raise ValueError('catalog_review_invalid_decisions')
        seen.add(sku)
    return sorted(set(covered)), removals


def review_completed_run(run_id: str, submit: Callable[[dict], dict]) -> dict[str, Any]:
    if not re.fullmatch(r'[a-zA-Z0-9_-]{1,120}', run_id):
        raise ValueError('catalog_review_invalid_run_id')
    paths = runner.artifact_paths(run_id)
    categories, server = _completed_scan(paths, run_id)
    with runner._terminal_commit_lock(paths):
        snapshot = arsenal_catalog.SHOP_FRONT_PATH.read_bytes()
        payload = json.loads(snapshot)
        prior = payload.get('last_catalog_review') or {}
        if prior.get('run_id') == run_id:
            return prior
        candidates = _review_candidates(payload, run_id, categories, server)
        frames = shop_frames(paths, run_id)
        with tempfile.TemporaryDirectory(prefix='catalog-review-', dir=paths['task_root']) as temporary:
            staging = Path(temporary)
            hashes = []
            for path in frames:
                with Image.open(path) as image:
                    filename = staging / path.with_suffix('.jpg').name
                    image.convert('RGB').save(filename, 'JPEG', quality=92, subsampling=0)
                hashes.append(hashlib.sha256(filename.read_bytes()).hexdigest())
            request = {
                'contract': 'arsenal-catalog-review.v1', 'run_id': run_id,
                'staging': staging.name,
                'frames': [{'name': path.with_suffix('.jpg').name, 'sha256': digest}
                           for path, digest in zip(frames, hashes, strict=True)],
                'categories': {key: recording.source_category_label(key) for key in sorted(categories)},
                'server': server, 'candidates': candidates,
                'catalog_sha256': hashlib.sha256(snapshot).hexdigest(),
            }
            response = submit(request)
        if (response.get('accepted') is not True or response.get('run_id') != run_id
                or response.get('model') != MODEL or response.get('frame_count') != len(frames)
                or not str(response.get('session_id') or '').startswith('arsenal-review-')):
            raise ValueError('catalog_review_invalid_session_receipt')
        covered, decisions = _certified_decisions(response['output'], candidates, categories, len(frames))
        removed = {row['sku'] for row in decisions}
        archive = paths['task_root'] / 'catalog_review.json'
        receipt = {
            'run_id': run_id, 'session_id': response['session_id'], 'model': MODEL,
            'frame_count': len(frames), 'fully_covered_categories': covered,
            'removed_skus': sorted(removed),
        }
        # Preserve original product rows and per-SKU evidence before publishing
        # the filtered catalog. The catalog marker is the commit receipt.
        runner._write_json(archive, {
            'run_id': run_id, 'session_id': response['session_id'], 'model': MODEL,
            'frames': request['frames'], 'catalog_sha256': request['catalog_sha256'],
            'fully_covered_categories': covered, 'decisions': decisions,
            'removed_products': [row for row in payload['products'] if row.get('sku') in removed],
        })
        payload['products'] = [row for row in payload['products'] if row.get('sku') not in removed]
        payload['entries'] = [row for row in payload.get('entries', []) if row.get('sku') not in removed]
        payload['last_catalog_review'] = receipt
        arsenal_catalog._write_shop_front_payload(payload, expected_snapshot=snapshot)
        return receipt
