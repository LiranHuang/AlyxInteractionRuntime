#!/usr/bin/env python3
"""Strict SKU validation runner for QQMA WOTB recharge flow.

This runner owns validation orchestration only. It starts the autonomous
login/bootstrap runner and waits for the runner terminal report; validation
credentials are encrypted before being written to the temporary dispatch
artifact.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

DEFAULT_INSTANCE_ROOT = Path(r"D:\AIRInstances\alyx")
os.environ.setdefault("ALYX_RUNTIME_ROOT", str(DEFAULT_INSTANCE_ROOT / "runtime"))
os.environ.setdefault("ALYX_STATE_ROOT", str(DEFAULT_INSTANCE_ROOT / "state"))
os.environ.setdefault("ALYX_ARTIFACT_ROOT", str(DEFAULT_INSTANCE_ROOT / "artifacts"))

from plugins.arsenal import arsenal_catalog, arsenal_orders  # noqa: E402
from plugins.arsenal import qqma_recharge_dispatcher, qqma_recharge_queue  # noqa: E402
from plugins.arsenal import qqma_recharge_runner_launcher  # noqa: E402
from plugins.arsenal.qqma_recharge_runner import artifact_paths, build_runner_control_contract  # noqa: E402
from alyx_interaction_runtime.app import air_mcp_client  # noqa: E402
from alyx_interaction_runtime.app.config_service import get_artifact_root  # noqa: E402

STORE_RUNNER_PATH = REPO_ROOT / "scripts" / "steam_wotb_store_page_runner.py"
RUN_ARTIFACT_ROOT = get_artifact_root()
DEFAULT_OPERATOR_USER_ID = "534612161"
DEFAULT_TARGET_SERVER = "asia"
STRICT_RUN_ID_PREFIX = "arsenal_validation_strict"
STRICT_STORE_SCROLLS_PER_CATEGORY_PASS = 2
STRICT_CATEGORY_PASSES = 2
QQMA_LOOP_MAX_WAIT_SECONDS = 1800
STRICT_STEPS = (
    "start_autonomous_login_runner",
    "runner_terminal",
)
TERMINAL_REPORT_STATUSES = {
    "purchase_completed",
    "authorization_click_skipped_no_purchase",
    "authorization_test_completed_no_purchase",
    "aborted_by_qqma",
    "login_failed_credentials_requested",
    "product_out_of_stock",
    "product_not_found",
    "order_cancelled_by_operator",
}
RUNNER_ENTRY_COMPLETION_STATUS = "runner_started"


def require_live_air_mcp() -> dict[str, Any]:
    """Fail before login unless the sole AIR queue owner is reachable.

    Desktop validation must never open AIR's active SQLite queue.  The
    authenticated MCP boundary owns submission and resolves the active account
    inside the AIR process, matching ordinary ingress and catalog scans.
    """
    status = air_mcp_client.call_tool("air.runtime_status", {}, timeout_seconds=12)
    account_id = str(status.get("account_id") or "").strip()
    if status.get("account_ready") is not True or not account_id:
        raise RuntimeError("AIR MCP account identity is not ready")
    return status


def strict_required_step_names() -> tuple[str, ...]:
    return STRICT_STEPS


def strict_step_screen_candidates() -> dict[str, tuple[str, ...]]:
    return {}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_store_runner() -> Any:
    spec = importlib.util.spec_from_file_location("strict_store_runner", STORE_RUNNER_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load store runner: {STORE_RUNNER_PATH}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[str(spec.name)] = module
    spec.loader.exec_module(module)
    return module


def product_price(product: dict[str, Any]) -> str:
    value = product.get("usd_price") or product.get("expected_usd_price") or product.get("max_usd_price")
    return f"{float(value):.2f}" if value is not None else ""


def task_safe_id(dispatch: dict[str, Any]) -> str:
    task_id = str(dispatch.get("task_id") or "").strip()
    return "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in task_id)


def command_history_dir(dispatch: dict[str, Any]) -> Path:
    return RUN_ARTIFACT_ROOT / "qqma_recharge_runs" / f"{task_safe_id(dispatch)}_command_history"


def intervention_report_path(dispatch: dict[str, Any]) -> Path:
    return RUN_ARTIFACT_ROOT / "qqma_recharge_runs" / f"{task_safe_id(dispatch)}_intervention_report.json"


def payment_authorization_marker_path(dispatch: dict[str, Any]) -> Path:
    return RUN_ARTIFACT_ROOT / "qqma_recharge_runs" / f"{task_safe_id(dispatch)}_payment_authorization_marker.json"


def logout_marker_path(dispatch: dict[str, Any]) -> Path:
    return RUN_ARTIFACT_ROOT / "qqma_recharge_runs" / f"{task_safe_id(dispatch)}_logout_marker.json"


def runner_status_path(dispatch: dict[str, Any]) -> Path:
    return RUN_ARTIFACT_ROOT / "qqma_recharge_runs" / f"{task_safe_id(dispatch)}_runner_status.json"


def marker_terminal_status(dispatch: dict[str, Any]) -> str:
    payment_marker = payment_authorization_marker_path(dispatch)
    logout_marker = logout_marker_path(dispatch)
    if not payment_marker.exists() or not logout_marker.exists():
        return ""
    try:
        payment = json.loads(payment_marker.read_text(encoding="utf-8"))
        logout = json.loads(logout_marker.read_text(encoding="utf-8"))
    except Exception:
        return ""
    if payment.get("skip_click_execution") is True and payment.get("executed") is False and logout.get("verified_logout") is True:
        return "authorization_click_skipped_no_purchase"
    return ""


def latest_command_action(dispatch: dict[str, Any]) -> tuple[str, float]:
    newest: Path | None = None
    history_dir = command_history_dir(dispatch)
    for path in history_dir.glob("*.json") if history_dir.exists() else []:
        if newest is None or path.stat().st_mtime > newest.stat().st_mtime:
            newest = path
    if newest is None:
        return "", 0.0
    action = newest.name.split("_", 1)[-1].removesuffix("_tool.json").removesuffix(".json")
    return action, newest.stat().st_mtime


def terminal_report_status(dispatch: dict[str, Any]) -> str:
    marker_status = marker_terminal_status(dispatch)
    if marker_status:
        return marker_status
    status_path = runner_status_path(dispatch)
    if status_path.exists():
        try:
            runner_status = json.loads(status_path.read_text(encoding="utf-8"))
        except Exception:
            runner_status = {}
        status = str(runner_status.get("status") or "")
        if status in TERMINAL_REPORT_STATUSES:
            return status
    path = intervention_report_path(dispatch)
    if not path.exists():
        return ""
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return ""
    status = str(parsed.get("status") or "")
    return status if status in TERMINAL_REPORT_STATUSES else ""


class StrictSkuValidator:
    def __init__(
        self,
        *,
        email: str,
        password: str,
        operator_user_id: str,
        target_server: str,
        run_id: str,
        start_index: int,
        end_index: int,
        target_sku: str = "",
    ) -> None:
        if not email or not password:
            raise ValueError("QQMA_VALIDATION_EMAIL and QQMA_VALIDATION_PASSWORD are required")
        self.email = email
        self.password = password
        self.operator_user_id = operator_user_id
        self.target_server = target_server
        self.run_id = run_id
        self.start_index = start_index
        self.end_index = end_index
        self.target_sku = str(target_sku or "").strip()
        self.order_run_token = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + f"N{time.time_ns()}P{os.getpid()}"
        self.report_path = RUN_ARTIFACT_ROOT / run_id / "report.json"
        self.report_path.parent.mkdir(parents=True, exist_ok=True)
        self.store_runner = load_store_runner()
        self.qqma_loop_max_wait_seconds = QQMA_LOOP_MAX_WAIT_SECONDS

    def dispatch_for(self, index: int, product: dict[str, Any]) -> dict[str, Any]:
        order_id = f"ARMVAL{self.order_run_token}SKU{index:03d}"
        task_id = f"qqma-recharge-{order_id}"
        price = product_price(product)
        confirmed_at = utc_now()
        authorization_expires_at = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
        dispatch = {
            "source_order_id": order_id,
            "task_id": task_id,
            "recharge_flow_mode": qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW,
            "user_id": str(self.operator_user_id),
            "operator_user_id": self.operator_user_id,
            "account_label": "ASIA / validation",
            "credential_resolution": {
                "owner": "validation_runtime_encrypted",
                "password_ciphertext_present": True,
            },
            "suppress_login_failure_user_notification": True,
            "username_secret_ref": f"validation_dispatch:{order_id}:login_account",
            "password_secret_ref": f"validation_dispatch:{order_id}:password_ciphertext",
            "wotb_account": {
                "server": self.target_server,
                "login_account": self.email,
                "account_passwords": {
                    "login_account": self.email,
                    "password_ciphertext": arsenal_orders.encrypt_secret(self.password),
                },
            },
            "target_server": self.target_server,
            "target_product_name": str(product.get("name") or ""),
            "product_category": str(product.get("category") or ""),
            "ingame_shop_category_hint": self.shop_category_candidates(product)[0],
            "shop_category_candidates": self.shop_category_candidates(product),
            "product_family": arsenal_catalog.product_family_info(product),
            "expected_usd_price": price,
            "max_usd_price": price,
            "payment_confirmation": {
                "confirmed": True,
                "confirmed_order_id": order_id,
                "required_master_reply": f"确认收款 {order_id}",
                "confirmed_at": confirmed_at,
                "operator_user_id": self.operator_user_id,
            },
            "order_authorization": {
                "authorized": True,
                "whitelist_product_id": str(product.get("sku") or ""),
                "expires_at": authorization_expires_at,
            },
            "final_purchase_execution": {
                "authorized": True,
                "authorized_by": "validation_skip_final_authorize",
                "mode": "live",
                "skip_click_execution": True,
            },
            "qqma_runner_control": build_runner_control_contract(task_id, order_id),
        }
        paths = artifact_paths(task_id)
        paths["dispatch"].parent.mkdir(parents=True, exist_ok=True)
        paths["dispatch"].write_text(json.dumps(dispatch, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return dispatch

    def write_dispatch(self, dispatch: dict[str, Any]) -> None:
        paths = artifact_paths(str(dispatch.get("task_id") or ""))
        paths["dispatch"].parent.mkdir(parents=True, exist_ok=True)
        paths["dispatch"].write_text(json.dumps(dispatch, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    def product_tag(self, product: dict[str, Any]) -> str:
        return ",".join(self.shop_category_candidates(product))

    def shop_category_candidates(self, product: dict[str, Any]) -> list[str]:
        candidates: list[str] = []
        raw_candidates = product.get("shop_category_candidates")
        if isinstance(raw_candidates, list):
            candidates.extend(str(item or "").strip() for item in raw_candidates)
        candidates.append(str(product.get("ingame_shop_category_hint") or "").strip())
        candidates.append(str(product.get("category") or "").strip())
        unique: list[str] = []
        seen: set[str] = set()
        for category in candidates:
            if not category or category in seen:
                continue
            if self.store_runner.category_slot_index(category) is None:
                continue
            seen.add(category)
            unique.append(category)
        return unique or ["discount"]

    def start_runner_and_wait_terminal(self, dispatch: dict[str, Any], steps: list[dict[str, Any]]) -> str:
        dispatch["recharge_flow_mode"] = qqma_recharge_queue.QQMA_INTERVENTION_RECHARGE_FLOW
        runner_started_at = time.monotonic()
        runner_info = qqma_recharge_runner_launcher.start_autonomous_login_runner(
            dispatch,
            operator_user_id=self.operator_user_id,
        )
        runner_start_duration = round(time.monotonic() - runner_started_at, 1)
        steps.append({
            "name": "start_autonomous_login_runner",
            "duration_seconds": runner_start_duration,
            "status": "started" if runner_info.get("started") else "start_failed",
            "entry_complete": bool(runner_info.get("started")),
            "entry_completion_status": RUNNER_ENTRY_COMPLETION_STATUS if runner_info.get("started") else "",
            "entry_completion_owner": "runner_start",
            "page_type": "",
            "screenshot": "",
            "runner": runner_info,
        })
        if not runner_info.get("started"):
            return "autonomous_login_runner_start_failed"
        print(
            f"RUNNER_ENTRY_STARTED {dispatch.get('source_order_id')} pid={runner_info.get('pid')} duration={runner_start_duration}",
            flush=True,
        )
        session_submit_started_at = time.monotonic()
        session_info = qqma_recharge_dispatcher.submit_recharge_dispatch(
            dispatch,
            operator_user_id=str(self.operator_user_id or ""),
            runner_info=runner_info,
        )
        steps.append({
            "name": "submit_qqma_main_control_session",
            "duration_seconds": round(time.monotonic() - session_submit_started_at, 1),
            "status": "submitted" if session_info.get("submitted") else "submit_failed",
            "page_type": "",
            "screenshot": "",
            "session": session_info,
        })
        if not session_info.get("submitted"):
            return "qqma_main_control_session_submit_failed"
        return self.wait_for_runner_terminal(dispatch, steps)

    def wait_for_runner_terminal(self, dispatch: dict[str, Any], steps: list[dict[str, Any]]) -> str:
        started = time.monotonic()
        while time.monotonic() - started < self.qqma_loop_max_wait_seconds:
            terminal_status = terminal_report_status(dispatch)
            if terminal_status:
                steps.append({
                    "name": "runner_terminal",
                    "duration_seconds": round(time.monotonic() - started, 1),
                    "status": terminal_status,
                    "page_type": "",
                    "screenshot": "",
                })
                return terminal_status
            time.sleep(5)
        steps.append({
            "name": "runner_terminal_incomplete",
            "duration_seconds": round(time.monotonic() - started, 1),
            "status": "timeout_without_terminal_report",
            "page_type": "",
            "screenshot": "",
        })
        return "runner_terminal_incomplete"

    def append_report(self, record: dict[str, Any]) -> None:
        if self.report_path.exists():
            data = json.loads(self.report_path.read_text(encoding="utf-8"))
        else:
            data = {
                "run_id": self.run_id,
                "mode": "strict_validation_skip_final_authorization_click",
                "strict_required_steps": list(STRICT_STEPS),
                "products": [],
            }
        data["updated_at"] = utc_now()
        data["mode"] = "strict_validation_skip_final_authorization_click"
        data["strict_required_steps"] = list(STRICT_STEPS)
        data["products"] = [item for item in data.get("products", []) if item.get("index") != record.get("index")]
        data["products"].append(record)
        data["products"].sort(key=lambda item: int(item.get("index") or 0))
        self.report_path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def run_one(self, index: int, product: dict[str, Any]) -> dict[str, Any]:
        dispatch = self.dispatch_for(index, product)
        steps: list[dict[str, Any]] = []
        started_at = utc_now()
        started = time.monotonic()
        status = "unknown"
        error = ""
        try:
            loop_status = self.start_runner_and_wait_terminal(dispatch, steps)
            status = f"runner_terminal:{loop_status}" if loop_status in TERMINAL_REPORT_STATUSES else (loop_status or "runner_terminal_incomplete")
        except Exception as exc:
            status = "runner_exception"
            error = str(exc)
        entry_step = next((step for step in steps if step.get("entry_complete")), {})
        record = {
            "index": index,
            "sku": product.get("sku"),
            "source_order_id": dispatch.get("source_order_id"),
            "task_id": dispatch.get("task_id"),
            "target_product_name": product.get("name"),
            "expected_usd_price": product_price(product),
            "category": product.get("category"),
            "tag": self.product_tag(product),
            "strict_start_required": True,
            "entry_completion_status": entry_step.get("entry_completion_status") or "",
            "entry_completion_owner": entry_step.get("entry_completion_owner") or "",
            "entry_duration_seconds": entry_step.get("duration_seconds") if entry_step else None,
            "entry_completed_before_qqma_submit": bool(entry_step),
            "started_at": started_at,
            "steps": steps,
            "status": status,
            "error": error,
            "finished_at": utc_now(),
            "duration_seconds": round(time.monotonic() - started, 1),
        }
        self.append_report(record)
        return record

    def run(self) -> int:
        products = arsenal_catalog.list_products()
        if self.target_sku:
            selected = [(index, product) for index, product in enumerate(products, start=1) if str(product.get("sku") or "") == self.target_sku]
            if len(selected) != 1:
                print(f"TARGET_SKU_NOT_FOUND {self.target_sku}", flush=True)
                return 3
        else:
            selected = [(index, products[index - 1]) for index in range(self.start_index, min(self.end_index, len(products)) + 1)]
            if not selected:
                print(f"EMPTY_SELECTION {self.start_index}..{self.end_index} catalog_size={len(products)}", flush=True)
                return 3
        for index, product in selected:
            print(f"RUN_SKU {index} {product.get('name')} tag={self.product_tag(product)} ${product_price(product)}", flush=True)
            record = self.run_one(index, product)
            print(f"DONE_SKU {index} {record['target_product_name']} tag={record.get('tag')} {record['status']} {record['duration_seconds']} report {self.report_path}", flush=True)
            if record["status"] == "runner_exception":
                return 2
        print(f"REPORT {self.report_path}", flush=True)
        return 0


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run strict QQMA SKU validation without final Steam authorization click.")
    parser.add_argument("--start-index", type=int, default=1)
    parser.add_argument("--end-index", type=int, default=0)
    parser.add_argument("--target-sku", default="", help="Select exactly one catalog product by stable SKU; preferred for acceptance runs.")
    parser.add_argument("--run-id", default=f"{STRICT_RUN_ID_PREFIX}_{datetime.now().strftime('%Y%m%d_%H%M%S')}")
    parser.add_argument("--operator-user-id", default=DEFAULT_OPERATOR_USER_ID)
    parser.add_argument("--target-server", default=DEFAULT_TARGET_SERVER)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    require_live_air_mcp()
    email = os.environ.get("QQMA_VALIDATION_EMAIL", "")
    password = os.environ.get("QQMA_VALIDATION_PASSWORD", "")
    if not email and not password:
        from plugins.arsenal.arsenal_catalog_update_runner import load_catalog_update_credentials
        email, password = load_catalog_update_credentials()
    validator = StrictSkuValidator(
        email=email,
        password=password,
        operator_user_id=args.operator_user_id,
        target_server=args.target_server,
        run_id=args.run_id,
        start_index=args.start_index,
        end_index=args.end_index,
        target_sku=args.target_sku,
    )
    return validator.run()


if __name__ == "__main__":
    raise SystemExit(main())
