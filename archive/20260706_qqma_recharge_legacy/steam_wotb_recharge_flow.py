#!/usr/bin/env python3
"""State machine gates for Steam WOTB QQMA recharge automation.

The M0 dry-run path still stops before login. The QQ order test path prepares
the live recharge lane to run through store navigation, product selection, and
the in-game buy button, then stop on the Steam authorization page without
clicking the final authorization button.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import sys
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = ROOT / "scripts/steam_wotb_qqma_task_schema.py"
STORE_RUNNER_PATH = ROOT / "scripts/steam_wotb_store_page_runner.py"


STATES = (
    "INIT",
    "LAUNCH_GAME",
    "LOCATE_WINDOW",
    "LOGIN",
    "OPEN_SHOP",
    "FIND_PRODUCT",
    "BUY_CONFIRM",
    "PAYMENT_GATE",
    "PAY",
    "VERIFY_ORDER",
    "LOGOUT",
    "REPORT",
)


@dataclass
class FlowEvent:
    state: str
    status: str
    reason: str
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


@dataclass
class FlowReport:
    ok: bool
    dry_run: bool
    stopped_at: str
    next_required_action: str
    payment_attempted: bool
    events: list[FlowEvent]
    mode: str = "m0_dry_run"
    task_id: str | None = None
    source_order_id: str | None = None
    target_product_name: str | None = None
    terminal_state: str | None = None
    requires_agent_decision: bool = False
    final_purchase_allowed: bool = False
    blocked_actions: list[str] = field(default_factory=list)
    terminal_requirements: list[str] = field(default_factory=list)
    canonical_runner: str | None = None


def load_json(path: str) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"script module not found: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def run_dry_flow(probe: dict[str, Any]) -> FlowReport:
    events: list[FlowEvent] = []

    preferred_path = probe.get("preferred_control_path", "blocked")
    blockers = probe.get("blockers") or []
    candidates = probe.get("candidate_game_windows") or []

    events.append(FlowEvent("INIT", "started", "Loaded M0 probe report."))

    if preferred_path == "blocked":
        reason = "M0 probe blocked: " + "; ".join(str(item) for item in blockers)
        events.append(FlowEvent("INIT", "blocked", reason))
        return FlowReport(
            ok=False,
            dry_run=True,
            stopped_at="INIT",
            next_required_action="Run M0 on a Windows GUI host with Steam/WOTB installed.",
            payment_attempted=False,
            events=events,
        )

    events.append(FlowEvent("INIT", "ok", f"Preferred control path: {preferred_path}."))

    if not candidates:
        events.append(FlowEvent("LAUNCH_GAME", "pending", "No Steam/WOTB window is currently visible."))
        return FlowReport(
            ok=False,
            dry_run=True,
            stopped_at="LAUNCH_GAME",
            next_required_action="Launch Steam WOTB, rerun M0, then capture M1 samples.",
            payment_attempted=False,
            events=events,
        )

    events.append(FlowEvent("LOCATE_WINDOW", "ok", f"Found {len(candidates)} candidate Steam/WOTB window(s)."))
    events.append(FlowEvent("LOGIN", "not_started", "Dry-run boundary: no credentials or login in M0/M1 prep."))

    return FlowReport(
        ok=True,
        dry_run=True,
        stopped_at="LOGIN",
        next_required_action="Capture login_page/lobby_page/shop_page samples for M1 recognizer.",
        payment_attempted=False,
        events=events,
    )


def run_order_test_flow(task: dict[str, Any], *, now: datetime | None = None) -> FlowReport:
    """Prepare one QQMA order to stop at the Steam authorization page.

    This is the canonical preflight for Leon's QQ-side purchase test. It makes
    the order target the source of truth and keeps ad-hoc live_* artifacts out
    of the execution lane.
    """

    schema = load_module(SCHEMA_PATH, "steam_wotb_qqma_task_schema_for_recharge_flow")
    result = schema.validate_task(task, now=now)
    task_id = task.get("task_id") if isinstance(task.get("task_id"), str) else None
    source_order_id = task.get("source_order_id") if isinstance(task.get("source_order_id"), str) else None
    target_product_name = task.get("target_product_name") if isinstance(task.get("target_product_name"), str) else None
    events: list[FlowEvent] = [FlowEvent("INIT", "started", "Loaded QQMA recharge task dispatch.")]
    blocked_actions = ["confirm_payment", "click_steam_authorize"]
    terminal_requirements = [
        "Steam authorization page is visible",
        "target product name matches the QQ order",
        "USD price matches the QQ order",
        "Steam final authorize button is visible",
        "Steam final authorize button is not clicked",
    ]

    if not result.ok:
        events.append(FlowEvent("INIT", "blocked", "; ".join(result.blockers)))
        return FlowReport(
            ok=False,
            dry_run=False,
            stopped_at="INIT",
            next_required_action="Reject the QQMA recharge task and wait for a fresh confirmed order dispatch.",
            payment_attempted=False,
            events=events,
            mode="qq_order_to_steam_authorization_page",
            task_id=task_id,
            source_order_id=source_order_id,
            target_product_name=target_product_name,
            terminal_state="steam_authorization_page",
            requires_agent_decision=True,
            final_purchase_allowed=False,
            blocked_actions=blocked_actions,
            terminal_requirements=terminal_requirements,
            canonical_runner="scripts/steam_wotb_store_page_runner.py",
        )

    if isinstance(task.get("final_purchase_execution"), dict):
        events.append(FlowEvent("PAYMENT_GATE", "blocked", "final_purchase_execution must be absent for QQ-side authorization-page test."))
        return FlowReport(
            ok=False,
            dry_run=False,
            stopped_at="PAYMENT_GATE",
            next_required_action="Remove final_purchase_execution before running the QQ-side test.",
            payment_attempted=False,
            events=events,
            mode="qq_order_to_steam_authorization_page",
            task_id=task_id,
            source_order_id=source_order_id,
            target_product_name=target_product_name,
            terminal_state="steam_authorization_page",
            requires_agent_decision=True,
            final_purchase_allowed=False,
            blocked_actions=blocked_actions,
            terminal_requirements=terminal_requirements,
            canonical_runner="scripts/steam_wotb_store_page_runner.py",
        )

    events.extend(
        [
            FlowEvent("INIT", "ok", "QQMA dispatch schema accepted; order target is the only product source of truth."),
            FlowEvent("LOGIN", "ready", "Use steam_wotb_login_once.py as the only login owner before store automation."),
            FlowEvent("OPEN_SHOP", "ready", "Runner must capture the current page and execute only agent_decision for the same screenshot."),
            FlowEvent("FIND_PRODUCT", "ready", f"Every product command must carry target_product_name={target_product_name}."),
            FlowEvent("BUY_CONFIRM", "ready", "click_product_buy is allowed only after product page name and USD price dual-signal match."),
            FlowEvent("PAYMENT_GATE", "stop", "Steam payment page must be rechecked for target product, USD price, and visible final authorize button, then stop before authorization."),
        ]
    )
    return FlowReport(
        ok=True,
        dry_run=False,
        stopped_at="PAYMENT_GATE",
        next_required_action="Run the QQMA order lane; stop and report only when the Steam authorization page shows the target product, USD price, and visible final authorize button.",
        payment_attempted=False,
        events=events,
        mode="qq_order_to_steam_authorization_page",
        task_id=task_id,
        source_order_id=source_order_id,
        target_product_name=target_product_name,
        terminal_state="steam_authorization_page",
        requires_agent_decision=True,
        final_purchase_allowed=False,
        blocked_actions=blocked_actions,
        terminal_requirements=terminal_requirements,
        canonical_runner="scripts/steam_wotb_store_page_runner.py",
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run Steam WOTB recharge state machine gates.")
    parser.add_argument("--probe-report", default="artifacts/steam_wotb_probe_latest.json")
    parser.add_argument("--task-json", help="QQMA dispatch JSON for the QQ-side authorization-page test.")
    parser.add_argument("--output", default="artifacts/steam_wotb_flow_dry_run_latest.json")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    report = run_order_test_flow(load_json(args.task_json)) if args.task_json else run_dry_flow(load_json(args.probe_report))
    payload = asdict(report)
    output_path = Path(args.output)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if report.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
