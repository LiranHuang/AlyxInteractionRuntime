from __future__ import annotations

import fcntl
import json
import os
import re
import tempfile
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from qq_agent_service.app.audit_logger import audit, preview_text
from qq_agent_service.app.arsenal_orders import ARSENAL_DIR
from qq_agent_service.app.time_service import beijing_iso

MARKET_PATH = ARSENAL_DIR / 'giftcard_market.json'
SOURCES_PATH = ARSENAL_DIR / 'giftcard_sources.json'
LOCK_PATH = ARSENAL_DIR / 'giftcard_market.lock'

USER_AGENT = 'QQAgent-GiftcardMarket/1.0'
BLOCKED_PATTERNS = re.compile(r'登录|验证码|滑块|人机|访问受限|安全验证|captcha|verify|login', re.I)
PRICE_PATTERNS = (
    re.compile(r'(?:¥|￥|CNY\s*)\s*([0-9]+(?:\.[0-9]{1,2})?)', re.I),
    re.compile(r'([0-9]+(?:\.[0-9]{1,2})?)\s*(?:元|CNY)', re.I),
)

DEFAULT_SOURCES: tuple[dict[str, Any], ...] = (
    {
        'source_id': 'taobao_appstore_100_search',
        'platform': 'taobao',
        'card_type': 'App Store',
        'face_value_cny': 100,
        'source_url': 'https://s.taobao.com/search?q=App%20Store%20100%20%E7%A4%BC%E5%93%81%E5%8D%A1',
        'seller_name_masked': '淘宝搜索低价区',
        'seller_risk_level': 'medium',
        'usable_for_pricing': False,
        'enabled': True,
        'notes': '联网抓取搜索页最低候选价；若触发登录/验证码则标记 blocked，仅供 master 人工确认。',
    },
    {
        'source_id': 'taobao_appstore_200_search',
        'platform': 'taobao',
        'card_type': 'App Store',
        'face_value_cny': 200,
        'source_url': 'https://s.taobao.com/search?q=App%20Store%20200%20%E7%A4%BC%E5%93%81%E5%8D%A1',
        'seller_name_masked': '淘宝搜索低价区',
        'seller_risk_level': 'medium',
        'usable_for_pricing': False,
        'enabled': True,
        'notes': '联网抓取搜索页最低候选价；若触发登录/验证码则标记 blocked，仅供 master 人工确认。',
    },
)


class GiftcardMarketLock:
    def __enter__(self):
        ARSENAL_DIR.mkdir(parents=True, exist_ok=True)
        self._fh = LOCK_PATH.open('a+', encoding='utf-8')
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX)
        return self

    def __exit__(self, exc_type, exc, tb):
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
        finally:
            self._fh.close()


def _read_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    try:
        if not path.exists():
            return json.loads(json.dumps(default, ensure_ascii=False))
        data = json.loads(path.read_text(encoding='utf-8'))
        return data if isinstance(data, dict) else json.loads(json.dumps(default, ensure_ascii=False))
    except Exception:
        return json.loads(json.dumps(default, ensure_ascii=False))


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.stem + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2, sort_keys=True)
            f.write('\n')
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.unlink(tmp)
        except Exception:
            pass


def _empty_market() -> dict[str, Any]:
    return {'version': 1, 'updated_at': '', 'candidates': [], 'blocked_sources': []}


def _default_sources_payload() -> dict[str, Any]:
    return {'version': 1, 'sources': [dict(row) for row in DEFAULT_SOURCES], 'updated_at': beijing_iso()}


def ensure_sources() -> None:
    with GiftcardMarketLock():
        if not SOURCES_PATH.exists():
            _write_json(SOURCES_PATH, _default_sources_payload())


def load_sources(*, enabled_only: bool = True) -> list[dict[str, Any]]:
    ensure_sources()
    data = _read_json(SOURCES_PATH, _default_sources_payload())
    sources = data.get('sources') if isinstance(data.get('sources'), list) else []
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in sources:
        if not isinstance(item, dict):
            continue
        row = dict(item)
        source_id = str(row.get('source_id') or '').strip()
        if not source_id or source_id in seen:
            continue
        if enabled_only and not bool(row.get('enabled', True)):
            continue
        row['source_id'] = source_id
        seen.add(source_id)
        rows.append(row)
    return rows


def load_market() -> dict[str, Any]:
    with GiftcardMarketLock():
        data = _read_json(MARKET_PATH, _empty_market())
        data.setdefault('candidates', [])
        data.setdefault('blocked_sources', [])
        _write_json(MARKET_PATH, data)
        return json.loads(json.dumps(data, ensure_ascii=False))


def _fetch_text(url: str, *, timeout_seconds: int = 6) -> str:
    req = urllib.request.Request(str(url), headers={'User-Agent': USER_AGENT, 'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.7'})
    with urllib.request.urlopen(req, timeout=max(1, int(timeout_seconds))) as resp:
        raw = resp.read(512_000)
        charset = resp.headers.get_content_charset() or 'utf-8'
    return raw.decode(charset, errors='replace')


def _extract_market_price(html: str) -> float | None:
    prices: list[float] = []
    for pattern in PRICE_PATTERNS:
        for match in pattern.finditer(html):
            try:
                value = round(float(match.group(1)), 2)
            except Exception:
                continue
            if 1 <= value <= 10000:
                prices.append(value)
    return min(prices) if prices else None


def _blocked_row(source: dict[str, Any], reason: str, checked_at: str) -> dict[str, Any]:
    return {
        'source_id': str(source.get('source_id') or ''),
        'platform': str(source.get('platform') or ''),
        'card_type': str(source.get('card_type') or ''),
        'face_value_cny': float(source.get('face_value_cny') or 0),
        'source_url': str(source.get('source_url') or ''),
        'status': 'blocked',
        'blocked_reason': reason,
        'checked_at': checked_at,
        'notes': str(source.get('notes') or ''),
    }


def _candidate_row(source: dict[str, Any], price: float, checked_at: str) -> dict[str, Any]:
    face = round(float(source.get('face_value_cny') or 0), 2)
    discount_rate = round(float(price) / face, 4) if face > 0 else 0.0
    return {
        'source_id': str(source.get('source_id') or ''),
        'platform': str(source.get('platform') or ''),
        'card_type': str(source.get('card_type') or ''),
        'face_value_cny': face,
        'market_price_cny': round(float(price), 2),
        'discount_rate': discount_rate,
        'seller_name_masked': str(source.get('seller_name_masked') or ''),
        'seller_risk_level': str(source.get('seller_risk_level') or 'medium'),
        'availability': 'unknown',
        'checked_at': checked_at,
        'usable_for_pricing': bool(source.get('usable_for_pricing', False)) and str(source.get('seller_risk_level') or '').lower() != 'high',
        'source_url': str(source.get('source_url') or ''),
        'status': 'ok',
        'notes': str(source.get('notes') or '仅供 master 参考，需人工确认'),
    }


def _is_manual_source(source: dict[str, Any]) -> bool:
    return str(source.get('source_type') or source.get('platform') or '').strip().lower() in {'manual', 'manual_quote'}


def upsert_manual_quote(*, face_value_cny: float, market_price_cny: float, card_type: str = 'App Store', platform: str = 'manual', notes: str = '') -> dict[str, Any]:
    face = round(float(face_value_cny or 0), 2)
    price = round(float(market_price_cny or 0), 2)
    if face <= 0 or price <= 0:
        raise ValueError('face_value_cny and market_price_cny must be positive')
    source_id = f'manual_{re.sub(r"[^a-z0-9]+", "_", str(card_type or "card").lower()).strip("_")}_{_money(face)}'
    row = {
        'source_id': source_id,
        'source_type': 'manual_quote',
        'platform': str(platform or 'manual').strip() or 'manual',
        'card_type': str(card_type or 'App Store').strip() or 'App Store',
        'face_value_cny': face,
        'static_price_cny': price,
        'seller_name_masked': str(platform or 'master手动录入').strip() or 'master手动录入',
        'seller_risk_level': 'medium',
        'usable_for_pricing': False,
        'enabled': True,
        'notes': str(notes or 'master 手动登录/人工确认后录入；仅供成本参考，不自动采购。'),
        'updated_at': beijing_iso(),
    }
    with GiftcardMarketLock():
        data = _read_json(SOURCES_PATH, _default_sources_payload())
        sources = data.get('sources') if isinstance(data.get('sources'), list) else []
        replaced = False
        next_sources: list[dict[str, Any]] = []
        for item in sources:
            if not isinstance(item, dict):
                continue
            if str(item.get('source_id') or '').strip() == source_id:
                next_sources.append(row)
                replaced = True
            else:
                next_sources.append(item)
        if not replaced:
            next_sources.append(row)
        data['version'] = 1
        data['sources'] = next_sources
        data['updated_at'] = beijing_iso()
        _write_json(SOURCES_PATH, data)
    audit('arsenal_giftcard_manual_quote_upserted', source_id=source_id, face_value_cny=face, market_price_cny=price)
    return row


def refresh_market(*, fetcher=None, timeout_seconds: int = 6, include_network: bool = True) -> dict[str, Any]:
    checked_at = beijing_iso()
    candidates: list[dict[str, Any]] = []
    blocked: list[dict[str, Any]] = []
    fetch = fetcher or _fetch_text
    for source in load_sources(enabled_only=True):
        if _is_manual_source(source):
            try:
                price = float(source.get('static_price_cny') or source.get('market_price_cny') or 0)
            except Exception:
                price = 0
            if price <= 0:
                blocked.append(_blocked_row(source, 'manual_price_missing', checked_at))
                continue
            candidates.append(_candidate_row(source, price, checked_at))
            continue
        if not include_network:
            continue
        url = str(source.get('source_url') or '').strip()
        if not url:
            blocked.append(_blocked_row(source, 'missing_source_url', checked_at))
            continue
        try:
            html = fetch(url, timeout_seconds=timeout_seconds)
        except urllib.error.HTTPError as exc:
            blocked.append(_blocked_row(source, f'http_{exc.code}', checked_at))
            continue
        except Exception as exc:
            blocked.append(_blocked_row(source, exc.__class__.__name__, checked_at))
            continue
        if BLOCKED_PATTERNS.search(str(html or '')):
            blocked.append(_blocked_row(source, 'login_or_captcha', checked_at))
            continue
        price = _extract_market_price(str(html or ''))
        if price is None:
            blocked.append(_blocked_row(source, 'price_not_found', checked_at))
            continue
        candidates.append(_candidate_row(source, price, checked_at))
    candidates.sort(key=lambda row: (str(row.get('card_type') or ''), float(row.get('face_value_cny') or 0), float(row.get('market_price_cny') or 999999)))
    data = {'version': 1, 'updated_at': checked_at, 'candidates': candidates, 'blocked_sources': blocked}
    with GiftcardMarketLock():
        _write_json(MARKET_PATH, data)
    audit('arsenal_giftcard_market_refreshed', candidate_count=len(candidates), blocked_count=len(blocked))
    return json.loads(json.dumps(data, ensure_ascii=False))


def best_candidates(*, limit: int = 8, max_face_value_cny: float | None = None) -> list[dict[str, Any]]:
    rows = [dict(row) for row in load_market().get('candidates') or [] if isinstance(row, dict)]
    if max_face_value_cny is not None:
        cap = float(max_face_value_cny or 0)
        rows = [row for row in rows if float(row.get('face_value_cny') or 0) <= cap]
    rows.sort(key=lambda row: (not bool(row.get('usable_for_pricing')), str(row.get('seller_risk_level') or 'medium'), float(row.get('market_price_cny') or 999999)))
    return rows[:max(1, int(limit or 8))]


def render_market_report(*, limit: int = 8) -> str:
    data = load_market()
    updated_at = str(data.get('updated_at') or '').strip() or '未刷新'
    candidates = best_candidates(limit=limit)
    blocked = [row for row in data.get('blocked_sources') or [] if isinstance(row, dict)]
    lines = ['【礼品卡联网比价｜master】', f'更新时间：{updated_at}']
    if candidates:
        lines.append('候选价：')
        for idx, row in enumerate(candidates, start=1):
            usable = '可参考' if bool(row.get('usable_for_pricing')) else '仅观察'
            lines.append(
                f"{idx}. {row.get('platform')}｜{row.get('card_type')}｜面值¥{_money(row.get('face_value_cny'))}｜"
                f"候选¥{_money(row.get('market_price_cny'))}｜折扣{_percent(row.get('discount_rate'))}｜"
                f"风险{row.get('seller_risk_level')}｜{usable}"
            )
    else:
        lines.append('候选价：暂无可用联网结果，请先发送“刷新礼品卡比价”。')
    if blocked:
        lines.append(f'阻塞源：{len(blocked)} 个')
        for row in blocked[:4]:
            lines.append(f"- {row.get('source_id')}：{row.get('blocked_reason')}")
    lines.append('说明：只给 master 做采购成本参考；不自动采购、不自动付款、不向用户展示。')
    return '\n'.join(lines)


def render_sources_report() -> str:
    sources = load_sources(enabled_only=False)
    lines = ['【礼品卡比价源｜master】']
    if not sources:
        lines.append('未配置比价源。')
        return '\n'.join(lines)
    for idx, row in enumerate(sources, start=1):
        enabled = '启用' if bool(row.get('enabled', True)) else '停用'
        price = ''
        if _is_manual_source(row):
            price = f"｜手动价¥{_money(row.get('static_price_cny') or row.get('market_price_cny'))}"
        lines.append(f"{idx}. {row.get('source_id')}｜{row.get('platform')}｜{row.get('card_type')}｜面值¥{_money(row.get('face_value_cny'))}{price}｜{enabled}")
    lines.append(f'配置文件：{SOURCES_PATH}')
    return '\n'.join(lines)


def render_order_hint(order: dict[str, Any]) -> str:
    payable = float(order.get('payable_cny') or 0)
    rows = best_candidates(limit=3, max_face_value_cny=max(payable * 3, 300))
    if not rows:
        data = load_market()
        updated_at = str(data.get('updated_at') or '').strip() or '未刷新'
        return f'礼品卡参考：暂无可用候选价（更新时间：{updated_at}），请发送“刷新礼品卡比价”。'
    lines = ['礼品卡参考成本：']
    for row in rows:
        lines.append(
            f"- {row.get('platform')} {row.get('card_type')} 面值¥{_money(row.get('face_value_cny'))} "
            f"候选¥{_money(row.get('market_price_cny'))} 风险{row.get('seller_risk_level')}"
        )
    return '\n'.join(lines)


def _money(value: Any) -> str:
    try:
        num = float(value or 0)
    except Exception:
        num = 0.0
    if num.is_integer():
        return str(int(num))
    return f'{num:.2f}'.rstrip('0').rstrip('.')


def _percent(value: Any) -> str:
    try:
        num = float(value or 0) * 100
    except Exception:
        num = 0.0
    return f'{num:.1f}%'
