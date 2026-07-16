from __future__ import annotations

import json
import importlib.util
import re
import shutil
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from qq_agent_service.app import arsenal_catalog, arsenal_orders
from qq_agent_service.app.audit_logger import audit
from qq_agent_service.app.outbound_service import send_group_mixed_text_image, send_group_text
from qq_agent_service.app.qqma_recharge_login_worker import (
    _artifact_paths,
    _autonomous_category_command,
    _autonomous_scroll_command,
    _autonomous_logout_command,
    _execute_local_first_runner_command,
    _load_observation_metadata,
    build_visible_shop_select_command,
    run_dispatch as run_recharge_login_dispatch,
)
from qq_agent_service.app.qqma_recharge_runner import RUN_ARTIFACT_ROOT, build_runner_control_contract
from qq_agent_service.app.time_service import beijing_iso


BERLIN_TZ = ZoneInfo("Europe/Berlin")
SCAN_GROUP_ID = "1051881741"
FIXED_LOGIN_ACCOUNT = "534612161@qq.com"
SCAN_CATEGORY_SEQUENCE: tuple[tuple[str, str], ...] = (
    ("hot", "当红爆款"),
    ("discount", "优惠"),
    ("tank", "坦克"),
    ("push", "推送"),
    ("container", "集装箱"),
)
OBSERVED_EUR_RE = re.compile(
    r'(?<![\d.])(?:€|EUR\s*)\s*(\d{1,3}(?:[.,]\d{2})?)(?![\d.])|'
    r'(?<![\d.])(\d{1,3}(?:[.,]\d{2})?)\s*(?:€|EUR|欧元)(?![\d.])',
    re.I,
)
SCAN_ALLOWED_WEEKDAYS = {0, 2, 4}
SCAN_TRIGGER_HOUR = 11
PRODUCT_ASSET_DIR = Path(__file__).resolve().parents[1] / "assets" / "arsenal" / "products" / "auto_scan"
QQAGENT_ROOT = Path(__file__).resolve().parents[2]
STORE_PAGE_RUNNER_PATH = QQAGENT_ROOT / "scripts" / "steam_wotb_store_page_runner.py"
PURCHASE_PLANNER_PATH = QQAGENT_ROOT / "scripts" / "steam_wotb_purchase_planner.py"
SERIES_QUANTITY_RE = re.compile(r"(?:^|[\s（(])x?\s*(\d{1,3})\s*(?:个|次|枚|张|箱)?\s*$", re.I)
TRAILING_QUANTITY_RE = re.compile(r"\s*x\s*\d{1,3}\s*$", re.I)
GOLD_RE = re.compile(r"金币\s*[:：]?\s*([0-9][0-9,\s]{1,8})|([0-9][0-9,\s]{1,8})\s*金币")
EXPIRY_DATE_RE = re.compile(r"(20\d{2}[./-]\d{1,2}[./-]\d{1,2}(?:\s+\d{1,2}:\d{2})?)")
EXPIRY_CN_RE = re.compile(r"(20\d{2}年\d{1,2}月\d{1,2}日(?:\s*\d{1,2}:\d{2})?)")
FAMILY_KEYWORDS = (
    ("sierra_picada_battle_order", ("进阶战令（Sierra Picada）", "扩展战令（Sierra Picada）")),
    ("anniversary_event_pass", ("周年庆任务战令", "周年庆强化器战令")),
)


def _page_type_value(metadata: dict[str, Any] | None, default: str = "unknown") -> str:
    if not isinstance(metadata, dict):
        return default
    page_type = str(metadata.get("page_type") or "").strip()
    return page_type or default


@dataclass
class ScanProduct:
    sku: str
    name: str
    category: str
    category_label: str
    usd_price: float
    base_price_cny: int
    image_path: str
    detail_screenshot_path: str
    detail_metadata_path: str
    contents: list[str]
    observed_expiry_text: str = ""
    expires_at: str = ""
    gold_amount: int = 0
    series_key: str = ""
    family_key: str = ""
    include_reason: str = ""
    source_detail: str = ""
    order_enabled: bool = True

    def as_dict(self) -> dict[str, Any]:
        return {
            "sku": self.sku,
            "name": self.name,
            "category": self.category,
            "category_label": self.category_label,
            "usd_price": self.usd_price,
            "base_price_cny": self.base_price_cny,
            "image_path": self.image_path,
            "detail_screenshot_path": self.detail_screenshot_path,
            "detail_metadata_path": self.detail_metadata_path,
            "contents": list(self.contents),
            "observed_expiry_text": self.observed_expiry_text,
            "expires_at": self.expires_at,
            "gold_amount": self.gold_amount,
            "series_key": self.series_key,
            "family_key": self.family_key,
            "include_reason": self.include_reason,
            "source_detail": self.source_detail,
            "order_enabled": self.order_enabled,
        }


def _read_json(path: Path, default: Any) -> Any:
    try:
        if not path.exists():
            return default
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if data is not None else default
    except Exception:
        return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _berlin_now() -> datetime:
    return _now_utc().astimezone(BERLIN_TZ)


def _current_weekly_scan_slot(now: datetime | None = None) -> str:
    local_now = (now or _berlin_now()).astimezone(BERLIN_TZ)
    slot = local_now.replace(hour=SCAN_TRIGGER_HOUR, minute=0, second=0, microsecond=0)
    return slot.isoformat()


def weekly_scan_due(now: datetime | None = None, state: dict[str, Any] | None = None) -> bool:
    local_now = (now or _berlin_now()).astimezone(BERLIN_TZ)
    if local_now.weekday() not in SCAN_ALLOWED_WEEKDAYS:
        return False
    slot = local_now.replace(hour=SCAN_TRIGGER_HOUR, minute=0, second=0, microsecond=0)
    if local_now < slot:
        return False
    payload = state if isinstance(state, dict) else load_sync_state()
    return str(payload.get("last_weekly_slot") or "") != slot.isoformat()


def sync_state_path() -> Path:
    return arsenal_catalog.ARSENAL_DIR / "scan_sync_state.json"


def scan_candidates_path() -> Path:
    return arsenal_catalog.ARSENAL_DIR / "scan_candidates.json"


def load_sync_state() -> dict[str, Any]:
    data = _read_json(sync_state_path(), {"version": 1, "last_weekly_slot": "", "last_run_at": "", "sent_notice_keys": []})
    return data if isinstance(data, dict) else {"version": 1}


def save_sync_state(state: dict[str, Any]) -> None:
    payload = dict(state)
    payload.setdefault("version", 1)
    _write_json(sync_state_path(), payload)


def _slugify(value: str) -> str:
    text = re.sub(r"[^\w\u4e00-\u9fff-]+", "_", str(value or "").strip(), flags=re.UNICODE)
    return re.sub(r"_+", "_", text).strip("_").lower() or "item"


def _normalize_series_title(name: str) -> str:
    text = str(name or "").strip()
    text = TRAILING_QUANTITY_RE.sub("", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip("（）() ").strip()


def _series_key_for_name(name: str) -> str:
    base = _normalize_series_title(name)
    if not SERIES_QUANTITY_RE.search(str(name or "")):
        return ""
    return _slugify(base)


def _family_key_for_name(name: str) -> str:
    text = str(name or "").strip()
    for family_key, variants in FAMILY_KEYWORDS:
        if text in variants:
            return family_key
    if text.startswith("幸运") and "级" in text:
        return "lucky_tier_container"
    return ""


def _extract_gold_amount(parts: list[str]) -> int:
    best = 0
    for part in parts:
        for match in GOLD_RE.finditer(str(part or "")):
            raw = match.group(1) or match.group(2) or ""
            digits = re.sub(r"[^\d]", "", raw)
            if not digits:
                continue
            value = int(digits)
            if value > best:
                best = value
    return best


def _bundle_gold_ratio_ok(contents: list[str], base_price_cny: int) -> bool:
    if base_price_cny <= 0:
        return False
    gold_amount = _extract_gold_amount(contents)
    if gold_amount <= 0:
        return False
    return (gold_amount / float(base_price_cny)) > 50.0


def _parse_expiry_text(text: str) -> tuple[str, str]:
    raw = str(text or "").strip()
    if not raw:
        return "", ""
    match = EXPIRY_CN_RE.search(raw) or EXPIRY_DATE_RE.search(raw)
    if not match:
        return "", raw
    observed = match.group(1).strip()
    normalized = observed.replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
    normalized = re.sub(r"\s+", " ", normalized).strip()
    if re.fullmatch(r"20\d{2}-\d{1,2}-\d{1,2}", normalized):
        normalized = normalized + " 00:00"
    try:
        dt = datetime.strptime(normalized, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo("Asia/Shanghai"))
        return dt.isoformat(), observed
    except ValueError:
        return "", observed


def _candidate_file_payload(
    *,
    scanned_rows: list[dict[str, Any]],
    selected_rows: list[dict[str, Any]],
    notices: list[dict[str, Any]],
    slot_keys: list[str],
    run_id: str,
    category_outcomes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "version": 1,
        "updated_at": beijing_iso(),
        "run_id": run_id,
        "scanned_count": len(scanned_rows),
        "selected_count": len(selected_rows),
        "category_outcomes": list(category_outcomes or []),
        "notices": notices,
        "shop_front_slot_keys": slot_keys,
        "scanned_candidates": scanned_rows,
        "selected_products": selected_rows,
    }


def _fixed_account_dispatch_seed() -> dict[str, Any]:
    candidates = sorted(RUN_ARTIFACT_ROOT.glob("*_dispatch.json"), reverse=True)
    for path in candidates:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        acct = payload.get("wotb_account") if isinstance(payload.get("wotb_account"), dict) else {}
        passwords = acct.get("account_passwords") if isinstance(acct.get("account_passwords"), dict) else {}
        if str(acct.get("login_account") or passwords.get("login_account") or "").strip() != FIXED_LOGIN_ACCOUNT:
            continue
        if not str(passwords.get("password_ciphertext") or "").strip():
            continue
        return payload
    raise RuntimeError(f"fixed account dispatch seed not found for {FIXED_LOGIN_ACCOUNT}")


def _build_scan_dispatch(run_id: str) -> dict[str, Any]:
    seed = _fixed_account_dispatch_seed()
    acct = seed.get("wotb_account") if isinstance(seed.get("wotb_account"), dict) else {}
    account_passwords = acct.get("account_passwords") if isinstance(acct.get("account_passwords"), dict) else {}
    source_order_id = f"ARMVAL{run_id}SKU000"
    task_id = f"arsenal-sync-{run_id}"
    return {
        "schema_version": "steam_wotb_qqma_task_v1",
        "task_id": task_id,
        "source_order_id": source_order_id,
        "user_id": "arsenal_catalog_sync",
        "account_label": f"{str(acct.get('server') or 'asia').upper()} / {str(acct.get('login_account') or FIXED_LOGIN_ACCOUNT)}",
        "username_secret_ref": f"arsenal_sync:{source_order_id}:login_account",
        "password_secret_ref": f"arsenal_sync:{source_order_id}:password_ciphertext",
        "target_product_name": "军火库同步扫描",
        "product_category": "discount",
        "max_usd_price": "999.99",
        "expected_usd_price": "",
        "store_entry_hint": "top_right_shop_cart",
        "shop_category_candidates": [key for key, _label in SCAN_CATEGORY_SEQUENCE],
        "ingame_shop_category_hint": "hot",
        "region": str(acct.get("server") or "asia"),
        "operator_user_id": "arsenal_catalog_sync",
        "payment_confirmation": {
            "confirmed": True,
            "confirmed_order_id": source_order_id,
            "confirmed_at": beijing_iso(),
            "required_master_reply": f"确认收款 {source_order_id}",
            "operator_user_id": "arsenal_catalog_sync",
        },
        "order_authorization": {
            "authorized": True,
            "expires_at": (_now_utc() + timedelta(hours=2)).isoformat(),
            "whitelist_product_id": "arsenal_sync_scan",
        },
        "wotb_account": {
            "server": str(acct.get("server") or "asia"),
            "login_account": str(acct.get("login_account") or FIXED_LOGIN_ACCOUNT),
            "account_passwords": {
                "login_account": str(account_passwords.get("login_account") or FIXED_LOGIN_ACCOUNT),
                "password_ciphertext": str(account_passwords.get("password_ciphertext") or ""),
            },
        },
        "credential_resolution": {
            "owner": "validation_runtime_encrypted",
            "order_id": source_order_id,
            "password_ciphertext_present": True,
        },
        "final_purchase_execution": {"skip_click_execution": True},
        "suppress_login_failure_user_notification": True,
        "qqma_runner_control": build_runner_control_contract(task_id, source_order_id),
    }


def _runner_paths(run_id: str) -> dict[str, Path]:
    paths = _artifact_paths(f"arsenal-sync-{run_id}")
    paths["command_history"].mkdir(parents=True, exist_ok=True)
    return paths


def _current_metadata_from_result(result: dict[str, Any]) -> dict[str, Any]:
    observation = {}
    if isinstance(result.get("post_action_capture"), dict):
        observation = result.get("post_action_capture") or {}
    elif isinstance(result.get("store_action"), dict):
        observation = result.get("store_action") or {}
    metadata = _load_observation_metadata(observation)
    return metadata if isinstance(metadata, dict) else {}


def _metadata_from_login_dispatch_status(status: dict[str, Any]) -> dict[str, Any]:
    post_login = status.get("post_login_observation") if isinstance(status.get("post_login_observation"), dict) else {}
    category_bootstrap = status.get("post_login_target_category_bootstrap") if isinstance(status.get("post_login_target_category_bootstrap"), dict) else {}
    category_result = category_bootstrap.get("result") if isinstance(category_bootstrap.get("result"), dict) else {}
    if category_result:
        metadata = _current_metadata_from_result(category_result)
        if metadata:
            return metadata
    shop_bootstrap = status.get("post_login_shop_bootstrap") if isinstance(status.get("post_login_shop_bootstrap"), dict) else {}
    shop_result = shop_bootstrap.get("result") if isinstance(shop_bootstrap.get("result"), dict) else {}
    if shop_result:
        metadata = _current_metadata_from_result(shop_result)
        if metadata:
            return metadata
    return _load_observation_metadata(post_login.get("post_dismiss_capture") or post_login.get("first_capture") or {})


def _load_path_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"module not found: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_store_runner_module():
    return _load_path_module(STORE_PAGE_RUNNER_PATH, "arsenal_catalog_sync_store_page_runner")


def _load_purchase_planner_module():
    return _load_path_module(PURCHASE_PLANNER_PATH, "arsenal_catalog_sync_purchase_planner")


def _enriched_metadata(metadata: dict[str, Any], *, target_product_name: str = "") -> dict[str, Any]:
    runner = _load_store_runner_module()
    enriched = runner.enrich_metadata_with_ocr(dict(metadata), target_product_name=target_product_name)
    infer = getattr(runner, "infer_page_type", None)
    if not callable(infer):
        raise AttributeError("store runner missing infer_page_type")
    return infer(enriched)


def _category_switch_command(dispatch: dict[str, Any], metadata: dict[str, Any], category: str) -> dict[str, Any]:
    command = _autonomous_category_command(dispatch, metadata, category)
    if not isinstance(command, dict):
        raise RuntimeError(f"category point unavailable for {category}")
    return command


def _return_to_shop_command(dispatch: dict[str, Any], *, page_type: str) -> dict[str, Any]:
    return {
        "schema_version": "qqma_runner_command_v1",
        "task_id": str(dispatch.get("task_id") or ""),
        "source_order_id": str(dispatch.get("source_order_id") or ""),
        "action": "return_to_shop",
        "reason": "arsenal sync captured current product detail and returns to the shop list for the next candidate",
        "agent_decision": {
            "page_type": str(page_type or "product_detail_page"),
            "reason": "arsenal sync detail capture return",
        },
    }


def _top_content_other_category_visible(metadata: dict[str, Any], current_category_label: str) -> bool:
    words = metadata.get("ocr_words")
    image_size = metadata.get("image_size")
    if not isinstance(words, list) or not isinstance(image_size, list) or len(image_size) != 2:
        return False
    try:
        width = max(1, int(image_size[0]))
        height = max(1, int(image_size[1]))
    except Exception:
        return False
    observed = set()
    for word in words:
        if not isinstance(word, dict):
            continue
        text = str(word.get("text") or "").strip()
        if not text:
            continue
        bbox = word.get("bbox")
        if not isinstance(bbox, list) or len(bbox) < 4:
            continue
        x, y = int(bbox[0]), int(bbox[1])
        if x <= int(width * 0.18) or y >= int(height * 0.18):
            continue
        observed.add(text)
    for _key, label in SCAN_CATEGORY_SEQUENCE:
        if label == current_category_label:
            continue
        if label in observed:
            return True
    return False


def _visible_shop_candidates(metadata: dict[str, Any], category: str, category_label: str) -> list[dict[str, Any]]:
    if _page_type_value(metadata, default="") != "shop_page":
        return []
    products = metadata.get("products")
    if not isinstance(products, list):
        return []
    rows_by_key: dict[tuple[str, int, int], dict[str, Any]] = {}
    for product in products:
        if not isinstance(product, dict):
            continue
        price = _parse_original_price_as_usd(product.get("price_usd"), product.get("usd_price"), product.get("price_text"))
        point = product.get("relative_center") or product.get("center") or product.get("point")
        product_name = str(product.get("product_name") or product.get("name") or "").strip()
        if not product_name or not isinstance(point, list) or len(point) != 2:
            continue
        row = {
            "product_name": product_name,
            "usd_price": float(price) if price is not None else 0.0,
            "relative_point": [int(point[0]), int(point[1])],
            "price_text": str(product.get("price_text") or ""),
            "category": category,
            "category_label": category_label,
            "requires_detail_usd_verification": bool(product.get("requires_detail_usd_verification") or price is None),
            "source": str(product.get("source") or ""),
        }
        key = (_slugify(product_name), round(int(point[0]) / 40), round(int(point[1]) / 40))
        prior = rows_by_key.get(key)
        if prior is None or (prior.get("usd_price") or 0.0) <= 0.0 < row["usd_price"]:
            rows_by_key[key] = row
    return list(rows_by_key.values())


def _detail_asset_path(run_id: str, category: str, name: str, usd_price: float) -> Path:
    stem = f"{run_id}_{category}_{_slugify(name)}_{str(usd_price).replace('.', '_')}"
    return PRODUCT_ASSET_DIR / f"{stem}.png"


def _copy_detail_screenshot(run_id: str, category: str, name: str, usd_price: float, screenshot_path: str) -> str:
    raw_path = str(screenshot_path or "").strip()
    if not raw_path:
        return ""
    source = Path(raw_path).resolve()
    if not source.exists() or not source.is_file():
        return ""
    target = _detail_asset_path(run_id, category, name, usd_price)
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return str(target)


def _parse_observed_eur(value: object) -> float | None:
    text = str(value or "")
    if not text:
        return None
    match = OBSERVED_EUR_RE.search(text)
    if not match:
        return None
    raw = (match.group(1) or match.group(2) or "").replace(",", ".")
    try:
        amount = float(raw)
    except ValueError:
        return None
    if amount <= 0:
        return None
    return amount


def _parse_original_price_as_usd(*values: object) -> float | None:
    planner = _load_purchase_planner_module()
    usd = planner.parse_structured_or_observed_usd(*values)
    if usd is not None and usd > 0:
        return usd
    for value in values:
        eur = _parse_observed_eur(value)
        if eur is not None:
            return arsenal_catalog.usd_price_from_eur(eur)
    return None


def _detail_usd_price(detail_metadata: dict[str, Any], candidate: dict[str, Any]) -> float | None:
    values: list[object] = [
        detail_metadata.get("price_usd"),
        detail_metadata.get("usd_price"),
        detail_metadata.get("price_text"),
        detail_metadata.get("ocr_text"),
    ]
    for key in ("products", "product_variants"):
        items = detail_metadata.get(key)
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            values.extend([
                item.get("price_usd"),
                item.get("usd_price"),
                item.get("price_text"),
                item.get("price"),
                item.get("text"),
            ])
    values.extend([candidate.get("price_text"), candidate.get("usd_price")])
    return _parse_original_price_as_usd(*values)


def _detail_capture_succeeded(detail_metadata: dict[str, Any]) -> bool:
    return _page_type_value(detail_metadata, default="") == "product_detail_page"


def _build_scan_product(
    *,
    run_id: str,
    category: str,
    category_label: str,
    candidate: dict[str, Any],
    detail_metadata: dict[str, Any],
    detail_screenshot_path: str,
    detail_metadata_path: str,
) -> ScanProduct:
    name = str(candidate.get("product_name") or "").strip()
    resolved_usd_price = _detail_usd_price(detail_metadata, candidate)
    usd_price = float(resolved_usd_price or 0.0)
    contents: list[str] = []
    raw_text = str(detail_metadata.get("ocr_text") or "")
    for part in re.split(r"[；;\n]+", raw_text):
        text = str(part or "").strip()
        if text and text not in contents:
            contents.append(text)
    expires_at, observed_expiry_text = _parse_expiry_text(raw_text)
    base_price_cny = arsenal_catalog.fixed_recharge_price_cny_from_usd(usd_price) or 0
    series_key = _series_key_for_name(name)
    family_key = _family_key_for_name(name)
    gold_amount = _extract_gold_amount(contents + [name])
    include_reason = "family" if family_key else ("series" if series_key else "usd_product")
    if series_key:
        include_reason = f"series:{series_key}"
    image_path = _copy_detail_screenshot(run_id, category, name, usd_price, detail_screenshot_path)
    return ScanProduct(
        sku=f"wotb_auto_{category}_{_slugify(name)}_{str(usd_price).replace('.', '_')}",
        name=name,
        category=category,
        category_label=category_label,
        usd_price=usd_price,
        base_price_cny=int(base_price_cny),
        image_path=image_path,
        detail_screenshot_path=str(detail_screenshot_path or ""),
        detail_metadata_path=str(detail_metadata_path or ""),
        contents=contents[:12],
        observed_expiry_text=observed_expiry_text,
        expires_at=expires_at,
        gold_amount=gold_amount,
        series_key=series_key,
        family_key=family_key,
        include_reason=include_reason,
    source_detail=(
        f"arsenal auto scan {category_label} / ${usd_price:.2f}"
        if usd_price > 0
        else f"arsenal auto scan {category_label} / detail USD pending"
    ),
        order_enabled=True,
    )


def _should_include_candidate(product: ScanProduct) -> tuple[bool, str]:
    if product.usd_price <= 0:
        return False, "missing_detail_usd_price"
    if product.series_key:
        return True, f"series:{product.series_key}"
    if product.family_key:
        return True, f"family:{product.family_key}"
    joined = " ".join(product.contents)
    is_bundle = "礼包" in product.name or "礼包" in joined or "订阅" in product.name or "战令" in product.name
    if not is_bundle:
        return True, "usd_product"
    if _bundle_gold_ratio_ok(product.contents + [product.name], product.base_price_cny):
        return True, "bundle_gold_ratio_gt_50"
    return False, "bundle_gold_ratio_le_50"


def _shop_front_slot_key(row: dict[str, Any]) -> str:
    if str(row.get("series_key") or ""):
        return f"series:{row.get('series_key')}"
    return f"product:{row.get('sku')}"


def _product_row_from_scan(scan: ScanProduct) -> dict[str, Any]:
    row = {
        "sku": scan.sku,
        "name": scan.name,
        "category": scan.category,
        "base_price_cny": scan.base_price_cny,
        "usd_price": scan.usd_price,
        "status": "available",
        "order_enabled": scan.order_enabled,
        "source": "arsenal_auto_scan",
        "source_detail": scan.source_detail,
        "updated_at": beijing_iso(),
        "contents": list(scan.contents),
        "image_paths": [scan.image_path] if scan.image_path else [],
        "detail_screenshot_path": scan.detail_screenshot_path,
        "detail_metadata_path": scan.detail_metadata_path,
        "display_in_catalog": False,
        "scan_managed": True,
    }
    if scan.expires_at:
        row["expires_at"] = scan.expires_at
    if scan.observed_expiry_text:
        row["observed_expiry_text"] = scan.observed_expiry_text
    if scan.series_key:
        row["series_key"] = scan.series_key
    if scan.family_key:
        row["family_key"] = scan.family_key
    if scan.gold_amount > 0:
        row["gold_amount"] = scan.gold_amount
    return row


def _merge_selected_products(selected: list[ScanProduct]) -> dict[str, Any]:
    shop_front = arsenal_catalog.shop_front_config()
    products = shop_front.get("products") if isinstance(shop_front.get("products"), list) else []
    existing: dict[str, dict[str, Any]] = {
        str(row.get("sku") or ""): dict(row)
        for row in (products if isinstance(products, list) else [])
        if isinstance(row, dict) and str(row.get("sku") or "")
    }
    previous_live = {sku for sku, row in existing.items() if str(row.get("status") or "available") == "available"}
    new_notice_rows: list[dict[str, Any]] = []
    for scan in selected:
        row = _product_row_from_scan(scan)
        prior = existing.get(scan.sku) or {}
        existing[scan.sku] = {**prior, **row}
        if scan.sku not in previous_live:
            new_notice_rows.append(existing[scan.sku])
    merged = list(existing.values())
    merged.sort(key=lambda row: (
        arsenal_catalog.CATEGORY_ORDER.index(str(row.get("category") or "")) if str(row.get("category") or "") in arsenal_catalog.CATEGORY_ORDER else 99,
        float(row.get("base_price_cny") or 0),
        str(row.get("name") or ""),
    ))
    shop_front["products"] = merged
    arsenal_catalog._write_shop_front_payload(shop_front)
    return {"catalog": {"version": 1, "products": merged, "updated_at": beijing_iso()}, "new_notice_rows": new_notice_rows}


def _front_entry_for_product(row: dict[str, Any]) -> dict[str, Any]:
    entry = {"type": "product", "sku": str(row.get("sku") or "")}
    contents = row.get("contents")
    has_contents = (
        isinstance(contents, list) and any(str(item or "").strip() for item in contents)
    ) or bool(str(contents or "").strip())
    if has_contents:
        entry["show_contents"] = True
    return entry


def _front_entry_for_series(series_key: str, title: str, skus: list[str], category: str) -> dict[str, Any]:
    return {
        "type": "series",
        "series_key": series_key,
        "title": title,
        "skus": list(skus),
        "category": category,
        "frontend_category": arsenal_catalog.frontend_category({"category": category, "name": title}),
    }


def _front_entries_from_selected(selected: list[ScanProduct]) -> list[dict[str, Any]]:
    by_series: dict[str, list[ScanProduct]] = {}
    singles: list[ScanProduct] = []
    for row in selected:
        if row.series_key:
            by_series.setdefault(row.series_key, []).append(row)
        else:
            singles.append(row)
    entries: list[dict[str, Any]] = []
    for row in sorted(singles, key=lambda item: (arsenal_catalog.CATEGORY_ORDER.index(item.category) if item.category in arsenal_catalog.CATEGORY_ORDER else 99, item.base_price_cny, item.name)):
        entries.append(_front_entry_for_product(_product_row_from_scan(row)))
    for series_key, rows in sorted(by_series.items()):
        rows.sort(key=lambda item: item.base_price_cny)
        entries.append(_front_entry_for_series(series_key, f"{_normalize_series_title(rows[0].name)}系列", [item.sku for item in rows], rows[0].category))
    return entries


def _rebuild_shop_front(selected: list[ScanProduct]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = _front_entries_from_selected(selected)
    entries.append({"type": "category_series", "series_key": "gold", "title": "金币/金券", "category": "gold"})
    entries.append({"type": "merit_recharge", "title": "军团功勋充值"})
    normalized: list[dict[str, Any]] = []
    for idx, entry in enumerate(entries, start=1):
        row = dict(entry)
        row["slot"] = idx
        normalized.append(row)
    shop_front = arsenal_catalog.shop_front_config()
    shop_front["entries"] = normalized
    arsenal_catalog._write_shop_front_payload(shop_front)
    return normalized


def _merge_missing_shop_front_entries(selected: list[ScanProduct]) -> tuple[list[dict[str, Any]], bool, int]:
    current = arsenal_catalog.shop_front_entries()
    candidate_entries = _front_entries_from_selected(selected)
    existing_keys = {_shop_front_slot_key(entry) for entry in current}
    missing_entries = [entry for entry in candidate_entries if _shop_front_slot_key(entry) not in existing_keys]
    if not missing_entries:
        return current, True, 0

    dynamic_entries = [
        dict(entry) for entry in current
        if str(entry.get("type") or "").strip() in {"product", "series"}
    ]
    static_entries = [
        dict(entry) for entry in current
        if str(entry.get("type") or "").strip() not in {"product", "series"}
    ]
    merged_entries = dynamic_entries + [dict(entry) for entry in missing_entries] + static_entries
    normalized: list[dict[str, Any]] = []
    for idx, entry in enumerate(merged_entries, start=1):
        row = dict(entry)
        row["slot"] = idx
        normalized.append(row)
    shop_front = arsenal_catalog.shop_front_config()
    shop_front["entries"] = normalized
    arsenal_catalog._write_shop_front_payload(shop_front)
    return normalized, False, len(missing_entries)


def _notice_groups(new_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    titles: dict[str, str] = {}
    image_paths: dict[str, str] = {}
    for row in new_rows:
        series_key = str(row.get("series_key") or "").strip()
        key = f"series:{series_key}" if series_key else f"product:{row.get('sku')}"
        grouped.setdefault(key, []).append(row)
        titles.setdefault(key, f"{_normalize_series_title(str(row.get('name') or ''))}系列" if series_key else str(row.get("name") or ""))
        images = row.get("image_paths") if isinstance(row.get("image_paths"), list) else []
        if images and key not in image_paths:
            image_paths[key] = str(images[0])
    notices: list[dict[str, Any]] = []
    for key, rows in grouped.items():
        rows.sort(key=lambda item: float(item.get("base_price_cny") or 0))
        lines = [f"【铁血军火库｜新品上架】{titles[key]}"]
        if key.startswith("series:"):
            for row in rows:
                lines.append(f"- {row.get('name')}：¥{arsenal_catalog._format_cny(row.get('base_price_cny'))}")  # type: ignore[attr-defined]
        else:
            row = rows[0]
            lines.append(f"售价：¥{arsenal_catalog._format_cny(row.get('base_price_cny'))}")  # type: ignore[attr-defined]
            contents = row.get("contents") if isinstance(row.get("contents"), list) else []
            if contents:
                lines.append("内容：" + "；".join(str(item) for item in contents[:4]))
        notices.append({"key": key, "title": titles[key], "text": "\n".join(lines), "image_path": image_paths.get(key, "")})
    return notices[:4]


def _send_new_product_notices(notices: list[dict[str, Any]], state: dict[str, Any]) -> list[dict[str, Any]]:
    sent_keys = {str(item) for item in state.get("sent_notice_keys") or []}
    sent: list[dict[str, Any]] = []
    for notice in notices:
        key = str(notice.get("key") or "")
        if not key or key in sent_keys:
            continue
        text = str(notice.get("text") or "").strip()
        image_path = str(notice.get("image_path") or "").strip()
        if image_path:
            result = send_group_mixed_text_image(SCAN_GROUP_ID, text, image_path, source="arsenal_catalog_auto_launch_notice", context={"group_id": SCAN_GROUP_ID})
        else:
            result = send_group_text(SCAN_GROUP_ID, text, source="arsenal_catalog_auto_launch_notice", context={"group_id": SCAN_GROUP_ID})
        sent.append({"key": key, "result": result})
        if bool(result.get("success")):
            sent_keys.add(key)
    state["sent_notice_keys"] = sorted(sent_keys)
    return sent


def _scan_category(
    dispatch: dict[str, Any],
    paths: dict[str, Path],
    metadata: dict[str, Any],
    category: str,
    category_label: str,
    run_id: str,
) -> tuple[list[ScanProduct], dict[str, Any]]:
    command = _category_switch_command(dispatch, metadata, category)
    category_result = _execute_local_first_runner_command(dispatch, paths, command)
    current = _enriched_metadata(_current_metadata_from_result(category_result))
    seen_keys: set[str] = set()
    scanned_rows: list[ScanProduct] = []
    stagnant_passes = 0
    while _page_type_value(current, default="") == "shop_page":
        if _top_content_other_category_visible(current, category_label):
            break
        visible = _visible_shop_candidates(current, category, category_label)
        new_visible = 0
        for candidate in visible:
            dedupe_key = f"{_slugify(candidate['product_name'])}:{candidate['usd_price']:.2f}"
            if dedupe_key in seen_keys:
                continue
            seen_keys.add(dedupe_key)
            new_visible += 1
            select_result = _execute_local_first_runner_command(
                dispatch,
                paths,
                build_visible_shop_select_command(
                    dispatch,
                    product_name=str(candidate["product_name"]),
                    relative_point=list(candidate["relative_point"]),
                    page_type="shop_page",
                    reason="arsenal sync reuses recharge-flow shop-card selection to open a visible USD product detail for catalog capture",
                ),
            )
            detail_observation = _current_metadata_from_result(select_result)
            detail_metadata = _enriched_metadata(detail_observation, target_product_name=str(candidate["product_name"]))
            if not _detail_capture_succeeded(detail_metadata):
                current = detail_metadata
                if _page_type_value(current, default="") != "shop_page":
                    break
                continue
            scanned_rows.append(
                _build_scan_product(
                    run_id=run_id,
                    category=category,
                    category_label=category_label,
                    candidate=candidate,
                    detail_metadata=detail_metadata,
                    detail_screenshot_path=str(detail_observation.get("image_path") or ""),
                    detail_metadata_path=str(detail_observation.get("metadata_path") or ""),
                )
            )
            back_result = _execute_local_first_runner_command(
                dispatch,
                paths,
                _return_to_shop_command(dispatch, page_type=_page_type_value(detail_metadata, default="product_detail_page")),
            )
            current = _enriched_metadata(_current_metadata_from_result(back_result))
            if _page_type_value(current, default="") != "shop_page":
                break
        if _page_type_value(current, default="") != "shop_page":
            break
        if new_visible == 0:
            stagnant_passes += 1
        else:
            stagnant_passes = 0
        if stagnant_passes >= 2:
            break
        scroll_result = _execute_local_first_runner_command(
            dispatch,
            paths,
            _autonomous_scroll_command(dispatch, current),
        )
        current = _enriched_metadata(_current_metadata_from_result(scroll_result))
    return scanned_rows, current


def run_scan_and_update(*, force: bool = False, send_notices: bool = True, launch_game: bool = True) -> dict[str, Any]:
    state = load_sync_state()
    if not force and not weekly_scan_due(state=state):
        return {"submitted": False, "reason": "not_due", "state": state}
    run_id = _now_utc().strftime("%Y%m%dT%H%M%SZ")
    dispatch = _build_scan_dispatch(run_id)
    paths = _runner_paths(run_id)
    login_status = run_recharge_login_dispatch(
        dispatch,
        wait_launch_seconds=90,
        continue_local_first=False,
        launch_game_first_attempt=launch_game,
    )
    if str(login_status.get("status") or "") != "login_runner_ready":
        raise RuntimeError(f"recharge login bootstrap failed: {login_status.get('status')}")
    current = _enriched_metadata(_metadata_from_login_dispatch_status(login_status))
    scanned: list[ScanProduct] = []
    category_outcomes: list[dict[str, Any]] = []
    for category, label in SCAN_CATEGORY_SEQUENCE:
        try:
            category_rows, current = _scan_category(dispatch, paths, current, category, label, run_id)
            scanned.extend(category_rows)
            category_outcomes.append({
                "category": category,
                "rows": len(category_rows),
                "page_type": _page_type_value(current, default=""),
                "status": "ok",
            })
        except Exception as exc:
            category_outcomes.append({
                "category": category,
                "rows": 0,
                "page_type": _page_type_value(current, default=""),
                "status": f"{type(exc).__name__}: {exc}",
            })
    logout_result = _execute_local_first_runner_command(dispatch, paths, _autonomous_logout_command(dispatch, current, "arsenal sync logout after scheduled store scan"))
    selected: list[ScanProduct] = []
    for row in scanned:
        include, reason = _should_include_candidate(row)
        row.include_reason = reason
        if include:
            selected.append(row)
    merged = _merge_selected_products(selected)
    shop_front_entries, preserved_existing_front, added_front_entries = _merge_missing_shop_front_entries(selected)
    sweep = arsenal_catalog.sweep_expired_products(force=True)
    notices = _notice_groups(list(merged.get("new_notice_rows") or []))
    sent_notices: list[dict[str, Any]] = []
    if send_notices:
        sent_notices = _send_new_product_notices(notices, state)
    state["last_weekly_slot"] = _current_weekly_scan_slot()
    state["last_run_at"] = _now_utc().isoformat()
    state["last_run_id"] = run_id
    save_sync_state(state)
    scanned_rows = [row.as_dict() for row in scanned]
    selected_rows = [row.as_dict() for row in selected]
    slot_keys = [_shop_front_slot_key(entry) for entry in shop_front_entries]
    _write_json(
        scan_candidates_path(),
        _candidate_file_payload(
            scanned_rows=scanned_rows,
            selected_rows=selected_rows,
            notices=notices,
            slot_keys=slot_keys,
            run_id=run_id,
            category_outcomes=category_outcomes,
        ),
    )
    audit(
        "arsenal_catalog_scan_sync_completed",
        run_id=run_id,
        category_outcomes=category_outcomes,
        scanned_count=len(scanned_rows),
        selected_count=len(selected_rows),
        shop_front_entry_count=len(shop_front_entries),
        preserved_existing_front=preserved_existing_front,
        added_front_entries=added_front_entries,
        notice_count=len(notices),
        sent_notice_count=len(sent_notices),
        expired_skus=list(sweep.get("expired_skus") or []),
    )
    return {
        "submitted": True,
        "run_id": run_id,
        "category_outcomes": category_outcomes,
        "scanned_count": len(scanned_rows),
        "selected_count": len(selected_rows),
        "shop_front_entry_count": len(shop_front_entries),
        "preserved_existing_front": preserved_existing_front,
        "added_front_entries": added_front_entries,
        "candidate_file": str(scan_candidates_path()),
        "logout_status": str(logout_result.get("status") or ""),
        "expired_skus": list(sweep.get("expired_skus") or []),
        "notice_count": len(notices),
        "sent_notice_count": len(sent_notices),
        "send_notices": bool(send_notices),
        "launch_game": bool(launch_game),
    }
