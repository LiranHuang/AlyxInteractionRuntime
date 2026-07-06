#!/usr/bin/env python3
"""M1 offline screen recognizer for Steam WOTB samples.

The recognizer reads a screenshot or capture metadata and returns a structured
ScreenObservation. It never controls the mouse, keyboard, game, Steam, or
payment page.
"""

from __future__ import annotations

import argparse
import json
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path


SCREEN_KEYWORDS = {
    "login_page": ("login", "sign in", "email", "password", "账号", "密码", "登录"),
    "loading_page": ("loading", "syncing", "synchronizing", "同步数据", "同步数据中", "正在加载", "加载中"),
    "lobby_page": ("battle", "garage", "play", "车辆", "车库", "战斗", "大厅"),
    "profile_page": ("profile", "player profile", "资料", "军团资料", "联赛历史", "场均经验", "精准度", "战斗嘉奖", "平均伤害", "拥有王牌勋章", "更改头像", "更改名称"),
    "training_room_page": ("training room", "训练房", "训练室", "队伍 a", "队伍 b", "队伍A", "队伍B", "随机地图", "战斗类型", "邀请至房间"),
    "shop_page": ("shop", "store", "offers", "bundle", "商店", "商城", "礼包", "当红爆款"),
    "product_detail_page": ("可能包含", "保底奖励", "每个", "集装箱", "售罄", "打开"),
    "product_popup": ("special offer", "limited offer", "bundle offer", "限时优惠", "特惠", "礼包详情", "立即购买"),
    "news_popup": ("news", "announcement", "公告", "新闻", "活动公告", "更新公告"),
    "task_popup": ("mission", "missions", "task", "tasks", "任务", "每日任务", "战斗任务"),
    "product_page": ("buy", "purchase", "price", "usd", "us$", "$", "dollar", "购买", "商品", "价格", "美元", "现金"),
    "payment_page": ("payment", "checkout", "steam wallet", "authorize", "付款", "支付", "订单"),
    "order_done": ("complete", "success", "thank", "receipt", "完成", "成功", "收据", "到账"),
}

EXCLUDED_PRODUCT_KEYWORDS = ("gold purchase", "金币购买", "金币", "gold")
USD_PRODUCT_KEYWORDS = ("usd", "us$", "$", "dollar", "美元", "现金")


def has_usd_anchor(text: str) -> bool:
    normalized = text.lower()
    return any(keyword in normalized for keyword in USD_PRODUCT_KEYWORDS)


def has_gold_purchase_anchor(text: str) -> bool:
    normalized = text.lower()
    return any(keyword in normalized for keyword in EXCLUDED_PRODUCT_KEYWORDS)


@dataclass
class ScreenObservation:
    state: str
    screen_id: str
    confidence: float
    anchors: list[str] = field(default_factory=list)
    screenshot_ref: str | None = None
    metadata_ref: str | None = None
    method: str = "unknown"
    blockers: list[str] = field(default_factory=list)
    observed_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


def read_metadata(path: Path) -> dict:
    if path.suffix.lower() != ".json":
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}


def sibling_metadata(path: Path) -> dict:
    if path.suffix.lower() == ".json":
        return read_metadata(path)
    json_path = path.with_suffix(".json")
    if json_path.exists():
        return read_metadata(json_path)
    return {}


def extract_text_with_optional_ocr(path: Path) -> tuple[str, list[str]]:
    blockers: list[str] = []
    if path.suffix.lower() not in {".png", ".jpg", ".jpeg", ".bmp"}:
        return "", blockers

    try:
        import pytesseract
        from PIL import Image
    except Exception as exc:
        blockers.append(f"OCR unavailable: {exc}")
        return "", blockers

    try:
        return pytesseract.image_to_string(Image.open(path)), blockers
    except Exception as exc:
        blockers.append(f"OCR failed: {exc}")
        return "", blockers


def classify_text(text: str) -> tuple[str, float, list[str]]:
    normalized = text.lower()
    compact = re.sub(r"\s+", "", normalized)
    if has_gold_purchase_anchor(normalized) and not has_usd_anchor(normalized):
        return "unknown", 0.0, ["excluded:gold_purchase"]

    best_screen = "unknown"
    best_hits: list[str] = []

    for screen_id, keywords in SCREEN_KEYWORDS.items():
        hits = [
            keyword
            for keyword in keywords
            if keyword.lower() in normalized or re.sub(r"\s+", "", keyword.lower()) in compact
        ]
        if len(hits) > len(best_hits):
            best_screen = screen_id
            best_hits = hits

    if not best_hits:
        return "unknown", 0.0, []

    confidence = min(0.85, 0.35 + len(best_hits) * 0.12)
    if best_screen == "shop_page" and "当红爆款" in best_hits:
        confidence = max(confidence, 0.55)
    return best_screen, confidence, best_hits


def classify_from_filename(path: Path) -> tuple[str, float, list[str]]:
    name = path.name.lower()
    for screen_id in SCREEN_KEYWORDS:
        if re.search(rf"(^|[_-]){re.escape(screen_id)}([_-]|$)", name):
            return screen_id, 0.6, [f"filename:{screen_id}"]
    return "unknown", 0.0, []


def metadata_search_text(metadata: dict) -> str:
    fields = [
        metadata.get("screen_id"),
        metadata.get("note"),
        metadata.get("product_name"),
        metadata.get("price_text"),
        metadata.get("currency"),
        metadata.get("payment_currency"),
    ]
    return " ".join(str(field) for field in fields if field is not None)


def classify_from_metadata(metadata: dict) -> tuple[str, float, list[str]]:
    screen_id = str(metadata.get("screen_id") or "unknown")
    if screen_id == "unknown":
        return "unknown", 0.1, ["metadata:unknown"]
    if screen_id == "product_page":
        text = metadata_search_text(metadata)
        if has_gold_purchase_anchor(text) and not has_usd_anchor(text):
            return "unknown", 0.0, ["excluded:gold_purchase"]
        if not has_usd_anchor(text):
            return "unknown", 0.0, ["missing:usd_product_anchor"]
    return screen_id, 0.75, [f"metadata:{screen_id}"]


def recognize(path: Path) -> ScreenObservation:
    metadata = sibling_metadata(path)
    text, blockers = extract_text_with_optional_ocr(path)

    if text.strip():
        screen_id, confidence, anchors = classify_text(text)
        if screen_id != "unknown":
            return ScreenObservation(
                state="M1_RECOGNIZE",
                screen_id=screen_id,
                confidence=confidence,
                anchors=anchors,
                screenshot_ref=str(path) if path.suffix.lower() != ".json" else metadata.get("image_path"),
                metadata_ref=str(path.with_suffix(".json")) if path.suffix.lower() != ".json" else str(path),
                method="ocr_keywords",
                blockers=blockers,
            )

    if metadata:
        screen_id, confidence, anchors = classify_from_metadata(metadata)
        return ScreenObservation(
            state="M1_RECOGNIZE",
            screen_id=screen_id,
            confidence=confidence,
            anchors=anchors,
            screenshot_ref=metadata.get("image_path") or (str(path) if path.suffix.lower() != ".json" else None),
            metadata_ref=str(path) if path.suffix.lower() == ".json" else str(path.with_suffix(".json")),
            method="capture_metadata",
            blockers=blockers,
        )

    screen_id, confidence, anchors = classify_from_filename(path)
    return ScreenObservation(
        state="M1_RECOGNIZE",
        screen_id=screen_id,
        confidence=confidence,
        anchors=anchors,
        screenshot_ref=str(path) if path.suffix.lower() != ".json" else None,
        metadata_ref=str(path) if path.suffix.lower() == ".json" else None,
        method="filename",
        blockers=blockers,
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Recognize a Steam/WOTB screen sample offline.")
    parser.add_argument("sample", help="Path to a screenshot or capture metadata JSON.")
    parser.add_argument("--output", help="Optional path to write observation JSON.")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    observation = recognize(Path(args.sample))
    payload = asdict(observation)
    text = json.dumps(payload, ensure_ascii=False, indent=2)

    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(text + "\n", encoding="utf-8")

    print(text)
    return 0 if observation.screen_id != "unknown" and observation.confidence >= 0.5 else 2


if __name__ == "__main__":
    raise SystemExit(main())
