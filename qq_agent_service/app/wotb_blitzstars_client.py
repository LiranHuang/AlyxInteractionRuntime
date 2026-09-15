from __future__ import annotations

import json
import re
from functools import lru_cache
from dataclasses import dataclass
from datetime import datetime, timezone
from http.cookiejar import CookieJar
from typing import Any
from urllib.parse import quote
from urllib.request import HTTPCookieProcessor, Request, build_opener
from urllib.error import HTTPError, URLError

BASE_URL = 'https://www.blitzstars.com'
BLITZSTATS_API_BASE = 'https://api.blitzstats.ru'
BLITZSTARS_APP_JS = '/app/40f1e0ef.app.js'
DEFAULT_TIMEOUT = 15.0
USER_AGENT = 'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36'

SERVER_ALIASES = {
    'asia': 'asia', '亚服': 'asia', '亚洲服': 'asia',
    'eu': 'eu', '欧服': 'eu',
    'na': 'na', '美服': 'na',
    'ru': 'ru', '俄服': 'ru', 'cis': 'ru',
    'cn': 'asia', '国服': 'asia',
}

API_REGION_ALIASES = {
    'asia': 'asia',
    'eu': 'eu',
    'ru': 'ru',
    'na': 'com',
    'com': 'com',
}

ROLE_LABELS = {
    'private': 'Private',
    'executive_officer': 'Deputy Commander',
    'commander': 'Commander',
}

DELTA_FIELDS = (
    'battles', 'wins', 'xp', 'damage_dealt', 'frags', 'survived_battles',
    'shots', 'hits', 'spotted', 'damage_received', 'capture_points',
    'dropped_capture_points', 'win_and_survived', 'battle_life_time',
)


class BlitzStarsUnavailable(Exception):
    pass


@dataclass
class BlitzStarsCandidate:
    account_id: int
    nickname: str
    server: str
    last_battle_time: int | None = None
    wn8: float | None = None
    clan_name: str | None = None
    clan_tag: str | None = None

    @property
    def blitzstars_url(self) -> str:
        return f'{BASE_URL}/player/{self.server}/{quote(self.nickname)}'

    def to_dict(self) -> dict[str, Any]:
        return {
            'account_id': self.account_id,
            'player_id': str(self.account_id),
            '_id': self.account_id,
            'nickname': self.nickname,
            'server': self.server,
            'region': self.server,
            'last_battle_time': self.last_battle_time,
            'statistics': {'wn8': self.wn8} if self.wn8 is not None else {},
            'clan': {
                'name': self.clan_name,
                'tag': self.clan_tag,
            } if self.clan_name or self.clan_tag else {},
            'blitzstars_url': self.blitzstars_url,
        }


class BlitzStarsClient:
    def __init__(self) -> None:
        self.cookie_jar = CookieJar()
        self.opener = build_opener(HTTPCookieProcessor(self.cookie_jar))
        self.base_headers = {
            'User-Agent': USER_AGENT,
            'Accept': 'application/json, text/plain, */*',
        }

    def close(self) -> None:
        return None

    def __enter__(self) -> 'BlitzStarsClient':
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _request_text(self, method: str, url: str, body: bytes | None = None) -> str:
        headers = dict(self.base_headers)
        if body is not None:
            headers['Content-Type'] = 'application/json;charset=UTF-8'
        req = Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=DEFAULT_TIMEOUT) as resp:
                return resp.read().decode('utf-8', errors='replace')
        except (HTTPError, URLError, TimeoutError) as exc:
            raise BlitzStarsUnavailable(str(exc)) from exc

    def get_json(self, path: str, *, expect_json: bool = True) -> Any:
        text = self._request_text('GET', f'{BASE_URL}{path}')
        if not expect_json:
            return text
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise BlitzStarsUnavailable('invalid_json_response') from exc

    def get_json_url(self, url: str, *, expect_json: bool = True) -> Any:
        text = self._request_text('GET', url)
        if not expect_json:
            return text
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise BlitzStarsUnavailable('invalid_json_response') from exc

    def get_json_absolute(self, url: str, *, expect_json: bool = True) -> Any:
        text = self._request_text('GET', url)
        if not expect_json:
            return text
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise BlitzStarsUnavailable('invalid_json_response') from exc

    def post_json(self, path: str, payload: dict[str, Any]) -> Any:
        body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        text = self._request_text('POST', f'{BASE_URL}{path}', body=body)
        try:
            return json.loads(text)
        except json.JSONDecodeError as exc:
            raise BlitzStarsUnavailable('invalid_json_response') from exc

    def search(self, nickname: str, server: str | None = None) -> list[dict[str, Any]]:
        return self.search_player_by_nickname(nickname, server)

    def search_player_by_nickname(self, nickname: str, server: str | None = None) -> list[dict[str, Any]]:
        normalized_server = normalize_server(server)
        candidates: list[dict[str, Any]] = []
        try:
            payload = {'name': nickname, 'region': normalized_server or 'asia'}
            data = self.post_json('/api/top/search', payload)
            if not isinstance(data, list):
                raise BlitzStarsUnavailable('search_invalid_response')
            candidates.extend(self._normalize_blitzstars_candidates(data, nickname, normalized_server))
        except BlitzStarsUnavailable:
            if normalized_server not in {None, 'ru'}:
                pass
        candidates.extend(self._search_wg_account_candidates(nickname, normalized_server))
        if normalized_server in {None, 'ru'}:
            try:
                candidates.extend(self._search_blitzstats_candidates(nickname, limit=8))
            except BlitzStarsUnavailable:
                pass
        candidates = _dedupe_candidates(candidates)
        exact = [c for c in candidates if str(c.get('nickname', '')).lower() == nickname.lower()]
        return exact or candidates

    def _search_wg_account_candidates(self, nickname: str, normalized_server: str | None = None) -> list[dict[str, Any]]:
        query = str(nickname or '').strip()
        if not query:
            return []
        app_ids = self._load_public_app_ids()
        servers = [normalized_server] if normalized_server else ['asia', 'eu', 'na', 'ru']
        candidates: list[dict[str, Any]] = []
        for server_code in [s for s in servers if s]:
            api_region = API_REGION_ALIASES.get(server_code, server_code)
            app_id = app_ids.get(api_region)
            if not app_id:
                continue
            try:
                data = self.get_json_url(
                    f'https://api.wotblitz.{api_region}/wotb/account/list/?application_id={app_id}&search={quote(query)}&limit=20'
                )
            except BlitzStarsUnavailable:
                continue
            if not isinstance(data, dict) or data.get('status') != 'ok':
                continue
            rows = data.get('data') if isinstance(data.get('data'), list) else []
            for item in rows:
                if not isinstance(item, dict):
                    continue
                account_id = _safe_int(item.get('account_id'))
                player_nickname = str(item.get('nickname') or '').strip()
                if not account_id or not player_nickname:
                    continue
                candidates.append({
                    'account_id': account_id,
                    'player_id': str(account_id),
                    '_id': account_id,
                    'nickname': player_nickname,
                    'server': server_code,
                    'region': server_code,
                    'statistics': {},
                    'clan': {},
                    'source': 'wg_account_list',
                })
        exact = [c for c in candidates if str(c.get('nickname', '')).lower() == query.lower()]
        return exact or candidates

    def _normalize_blitzstars_candidates(self, data: list[dict[str, Any]], nickname: str, normalized_server: str | None) -> list[dict[str, Any]]:
        candidates: list[BlitzStarsCandidate] = []
        for item in data:
            if not isinstance(item, dict):
                continue
            server_code = str(item.get('region', '') or '').lower()
            if normalized_server and server_code != normalized_server:
                continue
            candidate = BlitzStarsCandidate(
                account_id=_safe_int(item.get('_id')) or 0,
                nickname=str(item.get('nickname', '') or ''),
                server=server_code or normalized_server or 'asia',
                last_battle_time=_safe_int(item.get('last_battle_time')),
                wn8=_safe_float((item.get('statistics') or {}).get('wn8')),
                clan_name=((item.get('clan') or {}).get('name') if isinstance(item.get('clan'), dict) else None),
                clan_tag=((item.get('clan') or {}).get('tag') if isinstance(item.get('clan'), dict) else None),
            )
            if candidate.account_id and candidate.nickname:
                candidates.append(candidate)
        exact = [c for c in candidates if c.nickname.lower() == nickname.lower()]
        return [c.to_dict() for c in (exact or candidates)]

    def _search_blitzstats_candidates(self, nickname: str, limit: int = 8) -> list[dict[str, Any]]:
        data = self.get_json_absolute(f'{BLITZSTATS_API_BASE}/search/?string={quote(nickname)}&limit={int(limit)}')
        if not isinstance(data, dict):
            raise BlitzStarsUnavailable('blitzstats_search_invalid_response')
        players = data.get('players') or []
        if not isinstance(players, list):
            raise BlitzStarsUnavailable('blitzstats_search_invalid_players')
        candidates: list[dict[str, Any]] = []
        for item in players:
            if not isinstance(item, dict):
                continue
            account_id = _safe_int(item.get('account_id'))
            player_nickname = str(item.get('nickname') or '').strip()
            if not account_id or not player_nickname:
                continue
            clan = item.get('clan') if isinstance(item.get('clan'), dict) else {}
            candidates.append({
                'account_id': account_id,
                'player_id': str(account_id),
                '_id': account_id,
                'nickname': player_nickname,
                'server': 'ru',
                'region': 'ru',
                'statistics': {},
                'clan': {
                    'name': clan.get('name'),
                    'tag': clan.get('tag'),
                    'id': clan.get('clan_id'),
                } if clan else {},
                'source': 'blitzstats',
            })
        return candidates

    def fetch_profile(self, account_id: int | str) -> dict[str, Any]:
        data = self.get_json(f'/api/top/player/{account_id}')
        if not isinstance(data, dict) or not data.get('_id'):
            raise BlitzStarsUnavailable('invalid_profile')
        return data

    def fetch_blitzstats_profile(self, account_id: int | str) -> dict[str, Any]:
        data = self.get_json_absolute(f'{BLITZSTATS_API_BASE}/user/v2/?id={quote(str(account_id))}')
        if not isinstance(data, dict):
            raise BlitzStarsUnavailable('blitzstats_invalid_profile')
        user_data = data.get('userData') or {}
        if not isinstance(user_data, dict):
            raise BlitzStarsUnavailable('blitzstats_invalid_user_data')
        stats = user_data.get('statistics') or {}
        personal = user_data.get('personal') or {}
        lesta_data = personal.get('lestaData') or {}
        nickname = str(lesta_data.get('nickname') or personal.get('username') or '').strip()
        resolved_account_id = _safe_int(lesta_data.get('account_id')) or _safe_int(account_id)
        if not resolved_account_id or not nickname:
            raise BlitzStarsUnavailable('blitzstats_profile_missing_identity')
        profile = {
            '_id': resolved_account_id,
            'account_id': resolved_account_id,
            'nickname': nickname,
            'region': 'ru',
            'source': 'blitzstats',
            'last_battle_time': _safe_int(stats.get('last_battle_time')),
            'statistics': {
                'wn8': _safe_float(stats.get('wn8')),
                'all': {
                    'battles': _safe_int(stats.get('battles')),
                    'wins': _safe_int(stats.get('wins')),
                    'losses': _safe_int(stats.get('losses')),
                    'draws': _safe_int(stats.get('draws')),
                },
                'special': {
                    'winrate': _safe_float(stats.get('winRate')),
                    'dpb': _safe_float(stats.get('avgDamage')),
                },
            },
            'clan': {},
            '_blitzstats_user_tanks': data.get('userTanks') if isinstance(data.get('userTanks'), list) else [],
        }
        return profile

    def fetch_wg_account_profile(self, server: str, account_id: int | str) -> dict[str, Any]:
        normalized_server = normalize_server(server) or 'asia'
        api_region, app_id = self._resolve_api_region_and_app_id(normalized_server)
        resolved_account_id = _safe_int(account_id)
        if not app_id or not resolved_account_id:
            raise BlitzStarsUnavailable('wg_profile_missing_identity')
        data = self.get_json_url(
            f'https://api.wotblitz.{api_region}/wotb/account/info/?application_id={app_id}&account_id={resolved_account_id}'
        )
        if not isinstance(data, dict) or data.get('status') != 'ok':
            raise BlitzStarsUnavailable('wg_profile_invalid_response')
        payload = data.get('data') if isinstance(data.get('data'), dict) else {}
        item = payload.get(str(resolved_account_id)) if isinstance(payload, dict) else None
        if not isinstance(item, dict):
            raise BlitzStarsUnavailable('wg_profile_not_found')
        nickname = str(item.get('nickname') or '').strip()
        stats = item.get('statistics') if isinstance(item.get('statistics'), dict) else {}
        all_stats = stats.get('all') if isinstance(stats.get('all'), dict) else {}
        battles = _safe_int(all_stats.get('battles')) or 0
        wins = _safe_int(all_stats.get('wins')) or 0
        damage = _safe_int(all_stats.get('damage_dealt')) or 0
        profile = {
            '_id': resolved_account_id,
            'account_id': resolved_account_id,
            'nickname': nickname or str(resolved_account_id),
            'region': normalized_server,
            'source': 'wg/account/info',
            'created_at': item.get('created_at'),
            'updated_at': item.get('updated_at'),
            'last_battle_time': _safe_int(item.get('last_battle_time')),
            'statistics': {
                'wn8': None,
                'all': {
                    'battles': battles,
                    'wins': wins,
                    'losses': _safe_int(all_stats.get('losses')),
                    'draws': _safe_int(all_stats.get('draws')),
                    'damage_dealt': damage,
                    'frags': _safe_int(all_stats.get('frags')),
                    'xp': _safe_int(all_stats.get('xp')),
                },
                'special': {
                    'winrate': (wins / battles * 100.0) if battles else None,
                    'dpb': (damage / battles) if battles else None,
                },
            },
            'clan': {},
        }
        return profile

    def fetch_tank_history(self, account_id: int | str) -> list[dict[str, Any]]:
        data = self.get_json(f'/api/tankhistories/for/{account_id}')
        return data if isinstance(data, list) else []

    def fetch_tankopedia(self) -> dict[str, Any]:
        data = self.get_json('/bs-tankopedia.json')
        if isinstance(data, dict) and data.get('status') == 'ok':
            return data.get('data', {}) or {}
        raise BlitzStarsUnavailable('tankopedia_unavailable')

    def fetch_player_profile(self, server: str, player_id_or_nickname: int | str) -> dict[str, Any]:
        candidate = self._resolve_candidate(server, player_id_or_nickname)
        if not candidate:
            raise BlitzStarsUnavailable('player_not_found')
        try:
            profile = self.fetch_profile(candidate.account_id)
        except BlitzStarsUnavailable:
            profile = None
            if candidate.server == 'ru':
                try:
                    profile = self.fetch_blitzstats_profile(candidate.account_id)
                except BlitzStarsUnavailable:
                    profile = None
            if not profile:
                try:
                    profile = self.fetch_wg_account_profile(candidate.server, candidate.account_id)
                except BlitzStarsUnavailable:
                    profile = None
            if not profile:
                profile = self._fetch_profile_from_html(candidate.server, candidate.nickname)
            if not profile:
                raise
        profile.setdefault('region', candidate.server)
        profile.setdefault('nickname', candidate.nickname)
        profile.setdefault('_id', candidate.account_id)
        return profile

    def fetch_player_recent_activity(self, profile: dict[str, Any]) -> dict[str, Any]:
        last_battle_time = _safe_int(profile.get('last_battle_time'))
        days_since = None
        if last_battle_time:
            days_since = max(0, (datetime.now(timezone.utc) - datetime.fromtimestamp(last_battle_time, timezone.utc)).days)
        return {
            'last_battle_time': last_battle_time,
            'days_since_last_battle': days_since,
            'activity_status': activity_status_from_days(days_since),
        }

    def fetch_player_clan_info(self, profile: dict[str, Any]) -> dict[str, Any]:
        clan = profile.get('clan') or {}
        return {
            'clan_id': clan.get('id'),
            'clan_name': clan.get('name'),
            'clan_tag': clan.get('tag'),
            'role': clan.get('role'),
            'role_raw': clan.get('role_raw') or clan.get('role'),
            'joined_at': clan.get('joined_at'),
            'role_source': 'profile' if clan.get('role') else 'unavailable',
        }

    def fetch_clan_member_role(self, server: str, clan_id_or_tag: int | str | None, player_id_or_nickname: int | str) -> dict[str, Any]:
        candidate = self._resolve_candidate(server, player_id_or_nickname)
        if not candidate or not candidate.account_id:
            return {'ok': False, 'error': 'player_not_in_clan', 'role': None}
        normalized_server = normalize_server(server) or candidate.server or 'asia'
        api_region = API_REGION_ALIASES.get(normalized_server, normalized_server)
        app_ids = self._load_public_app_ids()
        application_id = app_ids.get(api_region)
        if not application_id:
            return {'ok': False, 'error': 'unsupported', 'role': None}
        try:
            accountinfo = self.get_json_url(
                f'https://api.wotblitz.{api_region}/wotb/clans/accountinfo/?application_id={application_id}&account_id={candidate.account_id}'
            )
        except BlitzStarsUnavailable:
            return {'ok': False, 'error': 'clan_page_unavailable', 'role': None}
        if not isinstance(accountinfo, dict) or accountinfo.get('status') != 'ok':
            return {'ok': False, 'error': 'parse_failed', 'role': None}
        data = accountinfo.get('data') or {}
        item = data.get(str(candidate.account_id)) if isinstance(data, dict) else None
        if not isinstance(item, dict):
            return {'ok': False, 'error': 'player_not_in_clan', 'role': None}
        clan_id = _safe_int(item.get('clan_id'))
        if clan_id_or_tag and str(clan_id_or_tag).isdigit() and clan_id and str(clan_id) != str(clan_id_or_tag):
            return {'ok': False, 'error': 'player_not_in_clan', 'role': None}
        clan_details = self._fetch_clan_details(api_region, application_id, clan_id)
        clan_tag = (clan_details.get('tag') if isinstance(clan_details, dict) else None) or (str(clan_id_or_tag) if clan_id_or_tag and not str(clan_id_or_tag).isdigit() else None)
        clan_name = (clan_details.get('name') if isinstance(clan_details, dict) else None)
        role_raw = str(item.get('role', '') or '').strip() or None
        role = ROLE_LABELS.get(str(role_raw or '').lower(), _humanize_role(role_raw))
        return {
            'ok': True,
            'clan_id': clan_id,
            'clan_tag': clan_tag,
            'clan_name': clan_name,
            'player_nickname': candidate.nickname,
            'role': role,
            'role_raw': role_raw,
            'joined_at': item.get('joined_at'),
            'source': 'wg/clans/accountinfo',
            'fetched_at': datetime.now(timezone.utc).isoformat(),
        }

    def fetch_player_top_tanks(self, account_id: int | str, limit: int = 3) -> list[dict[str, Any]]:
        profile_source = None
        try:
            profile_source = self.fetch_blitzstats_profile(account_id)
        except BlitzStarsUnavailable:
            profile_source = None
        if isinstance(profile_source, dict) and profile_source.get('source') == 'blitzstats':
            tanks = profile_source.get('_blitzstats_user_tanks') or []
            result: list[dict[str, Any]] = []
            for row in tanks[: max(0, limit)]:
                if not isinstance(row, dict):
                    continue
                tank_data = row.get('tankData') or {}
                stats = row.get('statistics') or {}
                result.append({
                    'tank_id': _safe_int(row.get('tank_id')),
                    'tank_name': str(tank_data.get('name') or 'Unknown'),
                    'tier': _safe_int(tank_data.get('tier')),
                    'battles': _safe_int(stats.get('battles')),
                    'winrate': _safe_float(stats.get('winRate')),
                    'average_damage': _safe_float(stats.get('avgDamage')),
                    'mastery': _safe_int(stats.get('mark_of_mastery')),
                })
            if result:
                return result[:limit]
        try:
            tankopedia = self.fetch_tankopedia()
        except BlitzStarsUnavailable:
            tankopedia = {}
        history = self.fetch_tank_history(account_id)
        latest = latest_tank_rows(history)
        top_rows = [x for x in latest.values() if _safe_int((x.get('all') or {}).get('battles'))]
        top_rows.sort(key=lambda x: _safe_int((x.get('all') or {}).get('battles')) or 0, reverse=True)
        results: list[dict[str, Any]] = []
        for row in top_rows[:max(0, limit)]:
            stats = row.get('all') or {}
            battles = _safe_int(stats.get('battles')) or 0
            wins = _safe_int(stats.get('wins')) or 0
            damage = _safe_int(stats.get('damage_dealt')) or 0
            tank_id = str(row.get('tank_id') or '')
            meta = tankopedia.get(tank_id, {}) if isinstance(tankopedia, dict) else {}
            results.append({
                'tank_id': _safe_int(tank_id),
                'tank_name': meta.get('name') or f'Tank {tank_id}',
                'tier': meta.get('tier'),
                'type': meta.get('type'),
                'mastery': row.get('mark_of_mastery'),
                'battles': battles,
                'winrate': (wins / battles * 100) if battles else None,
                'average_damage': (damage / battles) if battles else None,
                'last_battle_time': row.get('last_battle_time'),
                'wn8': _safe_float(row.get('wn8')),
            })
        return results

    def fetch_player_period_stats(self, account_id: int | str) -> dict[str, dict[str, Any]]:
        history = self.fetch_tank_history(account_id)
        return compute_period_stats(history)

    def search_clan_by_tag_or_name(self, query: str, server: str | None = None) -> list[dict[str, Any]]:
        q = str(query or '').strip()
        if not q:
            return []
        servers = [normalize_server(server)] if normalize_server(server) else ['asia', 'eu', 'na', 'ru']
        out: list[dict[str, Any]] = []
        for s in servers:
            api_region, app_id = self._resolve_api_region_and_app_id(s)
            if not app_id:
                continue
            try:
                data = self.get_json_url(
                    f'https://api.wotblitz.{api_region}/wotb/clans/list/?application_id={app_id}&search={quote(q)}&limit=20'
                )
            except BlitzStarsUnavailable:
                continue
            if not isinstance(data, dict) or data.get('status') != 'ok':
                continue
            payload = data.get('data') or []
            for item in (payload if isinstance(payload, list) else []):
                if not isinstance(item, dict):
                    continue
                out.append({
                    'server': s,
                    'region': s,
                    'clan_id': _safe_int(item.get('clan_id')),
                    'tag': str(item.get('tag') or ''),
                    'name': str(item.get('name') or ''),
                    'members_count': _safe_int(item.get('members_count')),
                })
        seen: set[tuple[str, int]] = set()
        uniq: list[dict[str, Any]] = []
        for x in out:
            cid = int(x.get('clan_id') or 0)
            k = (str(x.get('server') or ''), cid)
            if cid <= 0 or k in seen:
                continue
            seen.add(k)
            uniq.append(x)
        return uniq

    def fetch_clan_profile(self, server: str, clan_id_or_tag: int | str) -> dict[str, Any]:
        normalized_server = normalize_server(server) or 'asia'
        api_region, app_id = self._resolve_api_region_and_app_id(normalized_server)
        if not app_id:
            raise BlitzStarsUnavailable('unsupported_server')
        clan_id = _safe_int(clan_id_or_tag)
        if not clan_id:
            candidates = self.search_clan_by_tag_or_name(str(clan_id_or_tag or ''), normalized_server)
            if not candidates:
                raise BlitzStarsUnavailable('clan_not_found')
            clan_id = _safe_int(candidates[0].get('clan_id'))
        data = self.get_json_url(
            f'https://api.wotblitz.{api_region}/wotb/clans/info/?application_id={app_id}&clan_id={clan_id}&extra=members'
        )
        if not isinstance(data, dict) or data.get('status') != 'ok':
            raise BlitzStarsUnavailable('clan_profile_unavailable')
        payload = data.get('data') or {}
        item = payload.get(str(clan_id)) if isinstance(payload, dict) else None
        if not isinstance(item, dict):
            raise BlitzStarsUnavailable('clan_profile_unavailable')
        raw_members = item.get('members')
        members: list[dict[str, Any]] = []
        if isinstance(raw_members, list):
            members = [m for m in raw_members if isinstance(m, dict)]
        elif isinstance(raw_members, dict):
            members = [m for m in raw_members.values() if isinstance(m, dict)]
        leader = None
        deputies: list[dict[str, Any]] = []
        for m in members:
            if not isinstance(m, dict):
                continue
            role_raw = _norm_role_token(m.get('role') or m.get('Role') or m.get('Clan Role') or m.get('clan_role') or m.get('position') or m.get('member_role'))
            row = {
                'nickname': str(m.get('account_name') or m.get('nickname') or ''),
                'role': role_raw or None,
            }
            if role_raw in {'commander', 'clan commander', 'leader'} and not leader:
                leader = row
            if role_raw in {'executive officer', 'deputy commander', 'deputy'}:
                deputies.append(row)

        if not leader and str(item.get('leader_name') or '').strip():
            leader = {'nickname': str(item.get('leader_name') or '').strip(), 'role': 'commander'}

        clan_top_stats = self.fetch_clan_top_stats(normalized_server, clan_id, str(item.get('tag') or ''))

        return {
            'server': normalized_server,
            'clan_id': clan_id,
            'tag': str(item.get('tag') or ''),
            'name': str(item.get('name') or ''),
            'member_count': _safe_int(item.get('members_count')),
            'members_count': _safe_int(item.get('members_count')),
            'capacity': _safe_int(item.get('members_count')),
            'motto': item.get('motto') or item.get('description') or None,
            'leader': leader,
            'deputies': deputies,
            'blitzstars_url': f"{BASE_URL}/clan/{normalized_server}/{clan_id}" if clan_id else None,
            'created_at': item.get('created_at'),
            'description': item.get('description'),
            'emblem_set_id': item.get('emblem_set_id'),
            'clan_top_stats': clan_top_stats,
            'raw': item,
        }

    def fetch_clan_top_stats(self, server: str, clan_id: int, clan_tag: str = '') -> dict[str, Any] | None:
        normalized_server = normalize_server(server) or 'asia'
        # 0) Primary source: WG official account/info aggregation.
        try:
            api_region, app_id = self._resolve_api_region_and_app_id(normalized_server)
            if app_id:
                d0 = self.get_json_url(
                    f'https://api.wotblitz.{api_region}/wotb/clans/info/?application_id={app_id}&clan_id={int(clan_id)}'
                )
                item0 = ((d0.get('data') or {}).get(str(int(clan_id))) or {}) if isinstance(d0, dict) else {}
                members_ids = item0.get('members_ids') if isinstance(item0, dict) and isinstance(item0.get('members_ids'), list) else []
                if members_ids:
                    ids_csv = ','.join(str(x) for x in members_ids if str(x).strip())
                    data = self.get_json_url(
                        f'https://api.wotblitz.{api_region}/wotb/account/info/?application_id={app_id}&account_id={ids_csv}'
                    )
                    payload = data.get('data') if isinstance(data, dict) else {}
                    total_battles = 0
                    total_wins = 0
                    total_damage = 0
                    total_tier_weighted = 0.0
                    counted = 0
                    for v in (payload.values() if isinstance(payload, dict) else []):
                        if not isinstance(v, dict):
                            continue
                        alls = ((v.get('statistics') or {}).get('all') or {}) if isinstance(v.get('statistics'), dict) else {}
                        battles = _safe_int(alls.get('battles')) or 0
                        if battles <= 0:
                            continue
                        wins = _safe_int(alls.get('wins')) or 0
                        dmg = _safe_int(alls.get('damage_dealt')) or 0
                        avg_tier = _safe_float(alls.get('average_tier') or alls.get('avg_tier'))
                        total_battles += battles
                        total_wins += wins
                        total_damage += dmg
                        if avg_tier is not None:
                            total_tier_weighted += avg_tier * battles
                        counted += 1
                    if total_battles > 0 and counted > 0:
                        return {
                            'battles': total_battles,
                            'winrate': (total_wins / total_battles * 100.0),
                            'avg_damage': (total_damage / total_battles),
                            'avg_tier': (total_tier_weighted / total_battles) if total_tier_weighted > 0 else None,
                            'wn8': None,
                            'source': 'wg/account/info',
                        }
        except Exception:
            pass

        # 1) Secondary source: members aggregate stats from playersbyclan.
        try:
            api_region0, app_id0 = self._resolve_api_region_and_app_id(normalized_server)
            members_ids = []
            if app_id0:
                d0 = self.get_json_url(
                    f'https://api.wotblitz.{api_region0}/wotb/clans/info/?application_id={app_id0}&clan_id={int(clan_id)}'
                )
                item0 = ((d0.get('data') or {}).get(str(int(clan_id))) or {}) if isinstance(d0, dict) else {}
                if isinstance(item0, dict):
                    members_ids = item0.get('members_ids') if isinstance(item0.get('members_ids'), list) else []
        except Exception:
            members_ids = []
        if members_ids:
            try:
                if clan_tag:
                    try:
                        self.get_json(f'/clan/{normalized_server}/{quote(str(clan_tag))}', expect_json=False)
                    except Exception:
                        pass
                member_ids_csv = ','.join(str(x) for x in members_ids if str(x).strip())
                rows = self.post_json('/api/top/playersbyclan', {'memberIds': member_ids_csv})
            except BlitzStarsUnavailable:
                rows = []
            if isinstance(rows, list) and rows:
                total_battles = 0
                total_wins = 0.0
                total_damage = 0.0
                total_tier_weighted = 0.0
                total_wn8_weighted = 0.0
                counted = 0
                for r in rows:
                    if not isinstance(r, dict):
                        continue
                    st = r.get('statistics') if isinstance(r.get('statistics'), dict) else {}
                    battles = _safe_int(st.get('battles')) or 0
                    if battles <= 0:
                        continue
                    wins = _safe_float(st.get('wins'))
                    winrate = _safe_float(st.get('winrate'))
                    damage = _safe_float(st.get('damage_dealt') or st.get('damage'))
                    avg_tier = _safe_float(st.get('avg_tier') or st.get('average_tier'))
                    wn8 = _safe_float(st.get('wn8'))
                    if wins is None and winrate is not None:
                        wins = battles * winrate / 100.0
                    if damage is None:
                        dpb = _safe_float(st.get('dpb'))
                        if dpb is not None:
                            damage = dpb * battles
                    total_battles += battles
                    total_wins += (wins or 0.0)
                    total_damage += (damage or 0.0)
                    if avg_tier is not None:
                        total_tier_weighted += avg_tier * battles
                    if wn8 is not None:
                        total_wn8_weighted += wn8 * battles
                    counted += 1
                if total_battles > 0 and counted > 0:
                    return {
                        'battles': total_battles,
                        'winrate': (total_wins / total_battles * 100.0) if total_wins > 0 else None,
                        'avg_damage': (total_damage / total_battles) if total_damage > 0 else None,
                        'avg_tier': (total_tier_weighted / total_battles) if total_tier_weighted > 0 else None,
                        'wn8': (total_wn8_weighted / total_battles) if total_wn8_weighted > 0 else None,
                        'source': 'api/top/playersbyclan',
                    }

            # 0.5) Fallback: WG official account/info aggregation (no WN8).
            try:
                api_region, app_id = self._resolve_api_region_and_app_id(normalized_server)
                if app_id:
                    ids_csv = ','.join(str(x) for x in members_ids if str(x).strip())
                    data = self.get_json_url(
                        f'https://api.wotblitz.{api_region}/wotb/account/info/?application_id={app_id}&account_id={ids_csv}'
                    )
                    payload = data.get('data') if isinstance(data, dict) else {}
                    total_battles = 0
                    total_wins = 0
                    total_damage = 0
                    total_tier_weighted = 0.0
                    counted = 0
                    for v in (payload.values() if isinstance(payload, dict) else []):
                        if not isinstance(v, dict):
                            continue
                        alls = ((v.get('statistics') or {}).get('all') or {}) if isinstance(v.get('statistics'), dict) else {}
                        battles = _safe_int(alls.get('battles')) or 0
                        if battles <= 0:
                            continue
                        wins = _safe_int(alls.get('wins')) or 0
                        dmg = _safe_int(alls.get('damage_dealt')) or 0
                        avg_tier = _safe_float(alls.get('average_tier') or alls.get('avg_tier'))
                        total_battles += battles
                        total_wins += wins
                        total_damage += dmg
                        if avg_tier is not None:
                            total_tier_weighted += avg_tier * battles
                        counted += 1
                    if total_battles > 0 and counted > 0:
                        return {
                            'battles': total_battles,
                            'winrate': (total_wins / total_battles * 100.0),
                            'avg_damage': (total_damage / total_battles),
                            'avg_tier': (total_tier_weighted / total_battles) if total_tier_weighted > 0 else None,
                            'wn8': None,
                            'source': 'wg/account/info',
                        }
            except Exception:
                pass
        return None

    def fetch_clan_members(self, server: str, clan_id_or_tag: int | str) -> list[dict[str, Any]]:
        profile = self.fetch_clan_profile(server, clan_id_or_tag)
        raw_members = ((profile.get('raw') or {}).get('members') or [])
        if isinstance(raw_members, dict):
            members = [m for m in raw_members.values() if isinstance(m, dict)]
        else:
            members = raw_members if isinstance(raw_members, list) else []
        out: list[dict[str, Any]] = []
        for m in (members if isinstance(members, list) else []):
            if not isinstance(m, dict):
                continue
            period = m.get('period') if isinstance(m.get('period'), dict) else {}
            p30 = m.get('30days') if isinstance(m.get('30days'), dict) else (m.get('30d') if isinstance(m.get('30d'), dict) else {})
            top_stats = m.get('top_clan_member_stats') if isinstance(m.get('top_clan_member_stats'), dict) else {}
            top_30 = top_stats.get('30days') if isinstance(top_stats.get('30days'), dict) else (top_stats.get('30d') if isinstance(top_stats.get('30d'), dict) else {})
            merged = {}
            if isinstance(period, dict):
                merged.update(period)
            if isinstance(p30, dict):
                merged.update(p30)
            if isinstance(top_30, dict):
                merged.update(top_30)
            all_stats = m.get('statistics') if isinstance(m.get('statistics'), dict) else {}
            out.append({
                'account_id': _safe_int(m.get('account_id')),
                'nickname': str(m.get('account_name') or m.get('nickname') or ''),
                'role_raw': m.get('role') or m.get('Role') or m.get('Clan Role') or m.get('clan_role') or m.get('position') or m.get('member_role'),
                'joined_at': m.get('joined_at'),
                'battles_30d': _safe_int(merged.get('battles_30d') or merged.get('battles') or m.get('battles_30d')),
                'winrate_30d': _safe_float(merged.get('winrate_30d') or merged.get('winrate') or merged.get('wr') or m.get('winrate_30d')),
                'avg_damage_30d': _safe_float(merged.get('avg_damage_30d') or merged.get('avg_damage') or merged.get('avg_dmg') or merged.get('damage') or m.get('avg_damage_30d')),
                'wn8_30d': _safe_float(merged.get('wn8_30d') or merged.get('wn8') or merged.get('winrate8') or m.get('wn8_30d')),
                'last_battle_time': merged.get('last_battle_time') or m.get('last_battle_time') or all_stats.get('last_battle_time'),
                'server': profile.get('server'),
            })
        return out

    def fetch_clan_recent_changes(self, server: str, clan_id_or_tag: int | str) -> list[dict[str, Any]]:
        profile = self.fetch_clan_profile(server, clan_id_or_tag)
        raw = profile.get('raw') if isinstance(profile.get('raw'), dict) else {}
        changes = raw.get('recent_changes') if isinstance(raw.get('recent_changes'), list) else []
        return [x for x in changes if isinstance(x, dict)]

    def _resolve_api_region_and_app_id(self, server: str | None) -> tuple[str, str | None]:
        normalized_server = normalize_server(server) or 'asia'
        api_region = API_REGION_ALIASES.get(normalized_server, normalized_server)
        app_ids = self._load_public_app_ids()
        return api_region, app_ids.get(api_region)

    def build_player_profile(self, server: str, player_id_or_nickname: int | str, *, top_tank_limit: int = 3) -> dict[str, Any]:
        profile = self.fetch_player_profile(server, player_id_or_nickname)
        account_id = profile.get('_id') or player_id_or_nickname
        clan_info = self.fetch_player_clan_info(profile)
        if clan_info.get('clan_id') or clan_info.get('clan_tag'):
            role_result = self.fetch_clan_member_role(server, clan_info.get('clan_id') or clan_info.get('clan_tag'), account_id)
            if role_result.get('ok'):
                clan_info.update({
                    'clan_tag': role_result.get('clan_tag') or clan_info.get('clan_tag'),
                    'clan_name': role_result.get('clan_name') or clan_info.get('clan_name'),
                    'role': role_result.get('role'),
                    'role_raw': role_result.get('role_raw'),
                    'joined_at': role_result.get('joined_at'),
                    'role_source': role_result.get('source') or 'blitzstars',
                    'role_fetched_at': role_result.get('fetched_at'),
                    'role_error': '',
                })
            else:
                clan_info.update({
                    'role': clan_info.get('role') or None,
                    'role_raw': clan_info.get('role_raw') or None,
                    'joined_at': clan_info.get('joined_at') or None,
                    'role_source': 'unavailable',
                    'role_fetched_at': datetime.now(timezone.utc).isoformat(),
                    'role_error': role_result.get('error') or 'role_not_found',
                })
        result = {
            'profile': profile,
            'recent_activity': self.fetch_player_recent_activity(profile),
            'clan_info': clan_info,
            'period_stats': {'30d': None, '60d': None, '90d': None},
            'top_tanks': [],
        }
        try:
            result['period_stats'] = self.fetch_player_period_stats(account_id)
        except Exception:
            pass
        try:
            result['top_tanks'] = self.fetch_player_top_tanks(account_id, limit=top_tank_limit)
        except Exception:
            pass
        return result

    def _fetch_profile_from_html(self, server: str, nickname: str) -> dict[str, Any] | None:
        try:
            html = self.get_json(f'/player/{server}/{quote(nickname)}', expect_json=False)
        except BlitzStarsUnavailable:
            return None
        match = re.search(r'"_id"\s*:\s*(\d+).*?"nickname"\s*:\s*"([^"]+)".*?"region"\s*:\s*"([^"]+)"', html, re.S)
        if not match:
            return None
        return {
            '_id': int(match.group(1)),
            'nickname': match.group(2),
            'region': match.group(3).lower(),
        }

    def _resolve_candidate(self, server: str, player_id_or_nickname: int | str) -> BlitzStarsCandidate | None:
        if isinstance(player_id_or_nickname, int) or str(player_id_or_nickname).isdigit():
            account_id = int(player_id_or_nickname)
            try:
                profile = self.fetch_profile(account_id)
            except BlitzStarsUnavailable:
                return BlitzStarsCandidate(account_id=account_id, nickname=str(account_id), server=normalize_server(server) or 'asia')
            return BlitzStarsCandidate(
                account_id=account_id,
                nickname=str(profile.get('nickname', '') or account_id),
                server=str(profile.get('region', '') or normalize_server(server) or 'asia').lower(),
                last_battle_time=_safe_int(profile.get('last_battle_time')),
                wn8=_safe_float(((profile.get('statistics') or {}).get('wn8'))),
                clan_name=((profile.get('clan') or {}).get('name') if isinstance(profile.get('clan'), dict) else None),
                clan_tag=((profile.get('clan') or {}).get('tag') if isinstance(profile.get('clan'), dict) else None),
            )
        nick = str(player_id_or_nickname)
        candidates = self.search_player_by_nickname(nick, server)
        if not candidates:
            return None
        exact = [c for c in candidates if str(c.get('nickname', '')).lower() == nick.lower()]
        normalized_server = normalize_server(server)
        if normalized_server:
            exact = [c for c in exact if str(c.get('server', '') or c.get('region', '')).lower() == normalized_server]
        chosen = exact[0] if exact else candidates[0]
        return BlitzStarsCandidate(
            account_id=int(chosen.get('account_id') or chosen.get('_id') or 0),
            nickname=str(chosen.get('nickname', '') or ''),
            server=str(chosen.get('server', '') or chosen.get('region', '') or normalized_server or 'asia').lower(),
            last_battle_time=_safe_int(chosen.get('last_battle_time')),
            wn8=_safe_float((chosen.get('statistics') or {}).get('wn8')),
            clan_name=((chosen.get('clan') or {}).get('name') if isinstance(chosen.get('clan'), dict) else None),
            clan_tag=((chosen.get('clan') or {}).get('tag') if isinstance(chosen.get('clan'), dict) else None),
        )

    def _fetch_clan_details(self, api_region: str, application_id: str, clan_id: int | None) -> dict[str, Any] | None:
        if not clan_id:
            return None
        try:
            data = self.get_json_url(
                f'https://api.wotblitz.{api_region}/wotb/clans/info/?application_id={application_id}&clan_id={clan_id}'
            )
        except BlitzStarsUnavailable:
            return None
        if not isinstance(data, dict) or data.get('status') != 'ok':
            return None
        payload = data.get('data') or {}
        item = payload.get(str(clan_id)) if isinstance(payload, dict) else None
        return item if isinstance(item, dict) else None

    @staticmethod
    @lru_cache(maxsize=1)
    def _load_public_app_ids() -> dict[str, str]:
        with BlitzStarsClient() as client:
            js = client.get_json(BLITZSTARS_APP_JS, expect_json=False)
        match = re.search(r'const s=\{([^}]+)\},i=\[', js)
        if not match:
            return {}
        return {key: value for key, value in re.findall(r'([a-z]+):"([a-f0-9]+)"', match.group(1), re.I)}


def normalize_server(token: str | None) -> str | None:
    if not token:
        return None
    return SERVER_ALIASES.get(str(token).strip().lower())


def _safe_int(value: Any) -> int | None:
    try:
        return int(value)
    except Exception:
        return None


def _safe_float(value: Any) -> float | None:
    try:
        return float(value)
    except Exception:
        return None


def _norm_role_token(value: Any) -> str:
    text = str(value or '').strip().lower().replace('_', ' ')
    return re.sub(r'\s+', ' ', text)


def latest_tank_rows(history: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    latest: dict[int, dict[str, Any]] = {}
    for row in history:
        if not isinstance(row, dict):
            continue
        tank_id = _safe_int(row.get('tank_id'))
        if tank_id is None:
            continue
        prev = latest.get(tank_id)
        if not prev or (_safe_int(row.get('last_battle_time')) or 0) > (_safe_int(prev.get('last_battle_time')) or 0):
            latest[tank_id] = row
    return latest


def compute_period_stats(history: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    grouped: dict[int, list[dict[str, Any]]] = {}
    latest_ts = 0
    for row in history:
        if not isinstance(row, dict):
            continue
        tank_id = _safe_int(row.get('tank_id'))
        ts = _safe_int(row.get('last_battle_time'))
        if tank_id is None or ts is None:
            continue
        latest_ts = max(latest_ts, ts)
        grouped.setdefault(tank_id, []).append(row)
    results: dict[str, dict[str, Any]] = {}
    for days in (30, 60, 90):
        if not latest_ts:
            results[f'{days}d'] = empty_period_stats()
            continue
        cutoff = latest_ts - days * 86400
        totals = {field: 0 for field in DELTA_FIELDS}
        weighted_wn8 = 0.0
        weighted_tier = 0.0
        wn8_battles = 0
        changed = False
        for snapshots in grouped.values():
            ordered = sorted(snapshots, key=lambda item: _safe_int(item.get('last_battle_time')) or 0)
            latest = ordered[-1]
            if (_safe_int(latest.get('last_battle_time')) or 0) <= cutoff:
                continue
            earlier = None
            for row in reversed(ordered[:-1]):
                if (_safe_int(row.get('last_battle_time')) or 0) <= cutoff:
                    earlier = row
                    break
            delta = diff_snapshot_stats(latest.get('all') or {}, (earlier or {}).get('all') or {})
            battles = delta.get('battles', 0)
            if battles <= 0:
                continue
            changed = True
            for field in DELTA_FIELDS:
                totals[field] += max(0, delta.get(field, 0))
            wn8 = _safe_float(latest.get('wn8'))
            avg_tier = _safe_float(latest.get('average_tier') or latest.get('avg_tier') or latest.get('tier'))
            if wn8 is not None:
                weighted_wn8 += wn8 * battles
                wn8_battles += battles
            if avg_tier is not None:
                weighted_tier += avg_tier * battles
        if not changed:
            results[f'{days}d'] = empty_period_stats()
            continue
        battles = totals['battles']
        wins = totals['wins']
        damage = totals['damage_dealt']
        xp = totals['xp']
        survived = totals['survived_battles']
        frags = totals['frags']
        damage_received = totals['damage_received']
        results[f'{days}d'] = {
            'battles': battles,
            'winrate': (wins / battles * 100) if battles else None,
            'avg_damage': (damage / battles) if battles else None,
            'avg_xp': (xp / battles) if battles else None,
            'wn8': (weighted_wn8 / wn8_battles) if wn8_battles else None,
            'survived': survived,
            'survival_rate': (survived / battles * 100) if battles else None,
            'frags': frags,
            'frags_per_battle': (frags / battles) if battles else None,
            'damage_ratio': (damage / damage_received) if damage_received else None,
            'avg_tier': (weighted_tier / battles) if battles else None,
        }
    return results


def diff_snapshot_stats(newer: dict[str, Any], older: dict[str, Any]) -> dict[str, int]:
    delta: dict[str, int] = {}
    for field in DELTA_FIELDS:
        new_value = _safe_int(newer.get(field)) or 0
        old_value = _safe_int(older.get(field)) or 0
        delta[field] = max(0, new_value - old_value)
    return delta


def empty_period_stats() -> dict[str, Any]:
    return {
        'battles': None,
        'winrate': None,
        'avg_damage': None,
        'avg_xp': None,
        'wn8': None,
        'survived': None,
        'survival_rate': None,
        'frags': None,
        'frags_per_battle': None,
        'damage_ratio': None,
        'avg_tier': None,
    }


def activity_status_from_days(days_since: int | None) -> str:
    if days_since is None:
        return '暂无活跃记录'
    if days_since <= 7:
        return '7 天内活跃'
    if days_since <= 14:
        return '14 天未活跃'
    if days_since <= 30:
        return '30 天未活跃'
    return '长期未活跃'


def _humanize_role(role_raw: str | None) -> str | None:
    if not role_raw:
        return None
    return str(role_raw).replace('_', ' ').title()


def _dedupe_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    ordered: list[dict[str, Any]] = []
    seen: set[tuple[int, str]] = set()
    for item in candidates:
        if not isinstance(item, dict):
            continue
        account_id = _safe_int(item.get('account_id') or item.get('_id') or item.get('player_id'))
        server = str(item.get('server') or item.get('region') or '').lower()
        if not account_id or not server:
            continue
        key = (account_id, server)
        if key in seen:
            continue
        seen.add(key)
        ordered.append(item)
    return ordered


def search_player_by_nickname(nickname: str, server: str | None = None) -> list[dict[str, Any]]:
    with BlitzStarsClient() as client:
        return client.search_player_by_nickname(nickname, server)


def fetch_player_profile(server: str, player_id_or_nickname: int | str) -> dict[str, Any]:
    with BlitzStarsClient() as client:
        return client.fetch_player_profile(server, player_id_or_nickname)


def fetch_player_recent_activity(profile: dict[str, Any]) -> dict[str, Any]:
    with BlitzStarsClient() as client:
        return client.fetch_player_recent_activity(profile)


def fetch_player_clan_info(profile: dict[str, Any]) -> dict[str, Any]:
    with BlitzStarsClient() as client:
        return client.fetch_player_clan_info(profile)


def fetch_player_top_tanks(account_id: int | str, limit: int = 3) -> list[dict[str, Any]]:
    with BlitzStarsClient() as client:
        return client.fetch_player_top_tanks(account_id, limit=limit)


def fetch_player_period_stats(account_id: int | str) -> dict[str, dict[str, Any]]:
    with BlitzStarsClient() as client:
        return client.fetch_player_period_stats(account_id)


def fetch_clan_member_role(server: str, clan_id_or_tag: int | str | None, player_id_or_nickname: int | str) -> dict[str, Any]:
    with BlitzStarsClient() as client:
        return client.fetch_clan_member_role(server, clan_id_or_tag, player_id_or_nickname)


def fetch_tankopedia() -> dict[str, Any]:
    with BlitzStarsClient() as client:
        return client.fetch_tankopedia()


def search_clan_by_tag_or_name(query: str, server: str | None = None) -> list[dict[str, Any]]:
    with BlitzStarsClient() as client:
        return client.search_clan_by_tag_or_name(query, server)


def fetch_clan_profile(server: str, clan_id_or_tag: int | str) -> dict[str, Any]:
    with BlitzStarsClient() as client:
        return client.fetch_clan_profile(server, clan_id_or_tag)


def fetch_clan_members(server: str, clan_id_or_tag: int | str) -> list[dict[str, Any]]:
    with BlitzStarsClient() as client:
        return client.fetch_clan_members(server, clan_id_or_tag)


def fetch_clan_recent_changes(server: str, clan_id_or_tag: int | str) -> list[dict[str, Any]]:
    with BlitzStarsClient() as client:
        return client.fetch_clan_recent_changes(server, clan_id_or_tag)
