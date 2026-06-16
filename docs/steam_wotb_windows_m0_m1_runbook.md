# Steam WOTB Windows M0/M1 Runbook

## Purpose

This runbook moves the recharge automation project from local design to Windows host verification without using real credentials or payment.

## Current-Host Direct Run

The Windows game host is the same physical machine as this WSL workspace, so the main path is to call Windows PowerShell directly from WSL. This keeps files in the current workspace and avoids moving a bundle.

Run M0 directly:

```bash
'/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe' -NoProfile -Command '$env:PYTHONUTF8="1"; python scripts\steam_wotb_recharge_probe.py --pretty --output artifacts\steam_wotb_probe_windows_latest.json'
```

Run the dry-run boundary check directly:

```bash
'/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe' -NoProfile -Command '$env:PYTHONUTF8="1"; python scripts\steam_wotb_recharge_flow.py --probe-report artifacts\steam_wotb_probe_windows_latest.json --output artifacts\steam_wotb_flow_dry_run_windows_latest.json'
```

Capture the currently visible game page directly:

```bash
'/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe' -NoProfile -Command '$env:PYTHONUTF8="1"; python scripts\steam_wotb_capture_sample.py --screen-id shop_page --window-title-keyword "Blitz" --note "current WOTB shop page after direct Windows launch"'
```

Use `PYTHONUTF8=1` for Windows console output. Without it, PowerShell may fail to print JSON containing non-GBK characters.

## Optional Bundle Fallback

Only use the bundle path if the work must move to a different Windows host. From the b11 workspace, generate the Windows handoff bundle:

```bash
python3 scripts/steam_wotb_prepare_windows_bundle.py --output-dir artifacts/steam_wotb_windows_bundle --zip-output artifacts/steam_wotb_windows_bundle.zip
```

Move `artifacts/steam_wotb_windows_bundle.zip` to the Windows game host and unzip it into a short path, for example:

```powershell
Expand-Archive .\steam_wotb_windows_bundle.zip -DestinationPath C:\wotb_m0_m1
cd C:\wotb_m0_m1
```

The bundle contains `run_m0_m1.ps1`, this runbook, required scripts, and `manifest.json` with file checksums.

## Guided Windows Runner

Run the guided M0/M1 script from PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\run_m0_m1.ps1
```

The runner probes the host, runs a dry-run boundary check, then pauses before each sample capture. It still does not click, type, log in, buy, or pay. Use the manual commands below if the guided runner is inconvenient.

## M0 Probe

Run on the Windows game host:

```powershell
python scripts\steam_wotb_recharge_probe.py --pretty --output artifacts\steam_wotb_probe_latest.json
```

Expected outcomes:

- `preferred_control_path = windows_ui`: continue with UIA/Win32 window binding.
- `preferred_control_path = vision`: continue with screenshot/OCR/grid pointer.
- `preferred_control_path = blocked`: fix the reported blockers before continuing.

Do not continue to M1 if:

- Steam is missing.
- Screenshots are unavailable.
- No window input method is available.
- The host is not a Windows GUI session.

## M1 Sample Capture

Start Steam and WOTB manually. For each page, place the game window in a stable state, then run:

```powershell
python scripts\steam_wotb_capture_sample.py --screen-id login_page --window-title-keyword "Tanks" --note "login page baseline"
python scripts\steam_wotb_capture_sample.py --screen-id lobby_page --window-title-keyword "Tanks" --note "post-login lobby, test account only"
python scripts\steam_wotb_capture_sample.py --screen-id shop_page --window-title-keyword "Tanks" --note "shop landing page"
python scripts\steam_wotb_capture_sample.py --screen-id product_page --window-title-keyword "Tanks" --note "USD cash product page, no purchase"
python scripts\steam_wotb_capture_sample.py --screen-id payment_page --window-title-keyword "Tanks" --note "payment page sample, no click"
python scripts\steam_wotb_capture_sample.py --screen-id order_done --window-title-keyword "Tanks" --note "completed order sample if manually available"
```

`--label` is accepted as an alias for `--screen-id`.

If window-title matching fails, omit `--window-title-keyword` and capture fullscreen:

```powershell
python scripts\steam_wotb_capture_sample.py --screen-id login_page --note "fullscreen fallback"
```

## Dry-Run State Machine

After M0, run:

```powershell
python scripts\steam_wotb_recharge_flow.py --probe-report artifacts\steam_wotb_probe_latest.json --output artifacts\steam_wotb_flow_dry_run_latest.json
```

This only verifies the state machine boundary. It does not log in, buy, or pay.

## Required Evidence For M1

Collect these files before recognizer implementation:

- `artifacts/steam_wotb_probe_latest.json`
- `artifacts/steam_wotb_flow_dry_run_latest.json`
- `artifacts/steam_wotb_samples/login_page_*.png`
- `artifacts/steam_wotb_samples/lobby_page_*.png`
- `artifacts/steam_wotb_samples/shop_page_*.png`
- `artifacts/steam_wotb_samples/product_page_*.png`
- `artifacts/steam_wotb_samples/payment_page_*.png`

## M1 Recognition Check

Run the offline recognizer on each captured sample:

```powershell
python scripts\steam_wotb_screen_recognizer.py artifacts\steam_wotb_samples\login_page_YYYYMMDDTHHMMSSZ.png --output artifacts\steam_wotb_observation_login_page.json
python scripts\steam_wotb_screen_recognizer.py artifacts\steam_wotb_samples\shop_page_YYYYMMDDTHHMMSSZ.png --output artifacts\steam_wotb_observation_shop_page.json
```

Expected:

- `screen_id` matches the captured page label.
- `confidence >= 0.5` for metadata/filename based recognition.
- If OCR is installed, keyword anchors may raise confidence.
- `product_page` samples must be USD/cash purchase products. Gold-only products are exclusion samples and cannot enter M2/M3 action planning.

Then run the batch recognizer:

```powershell
python scripts\steam_wotb_recognize_samples.py --samples-dir artifacts\steam_wotb_samples --output artifacts\steam_wotb_recognition_summary_latest.json
```

Expected:

- `ok=true` only when every collected sample is recognized.
- `unknown=0` before entering M2.
- Any unknown sample must be re-captured or given a stronger label before it can drive UI actions.

Local tool regression:

```powershell
python scripts\test_steam_wotb_recharge_tools.py
```

## Grid Hotspot Preview

Create a 12x8 grid overlay for any page that needs visual clicking:

```powershell
python scripts\steam_wotb_grid_overlay.py artifacts\steam_wotb_samples\shop_page_YYYYMMDDTHHMMSSZ.png --rows 8 --cols 12 --output artifacts\steam_wotb_samples\shop_page_grid.png --json-output artifacts\steam_wotb_samples\shop_page_grid.json
```

Use the JSON cell IDs as planning labels only. The grid script does not move the pointer.

Before QQA dispatches any QQMA recharge task JSON, run the payment confirmation gate. QQA may only dispatch after master replies with the exact matching ARM order confirmation:

```powershell
python scripts\steam_wotb_qqa_dispatch_gate.py --order-json artifacts\steam_wotb_pending_order.json --master-reply "确认收款 ARM202606040001" --output artifacts\steam_wotb_qqa_dispatch_gate_latest.json
```

If the reply text is not exactly `确认收款 <ARM订单号>`, or the ARM order id does not match the pending order `source_order_id`, the result stays `waiting_master_payment_confirmation` and no QQMA dispatch JSON is produced.

Before QQMA opens WOTB or reads any account secret, validate the dispatch JSON:

```powershell
python scripts\steam_wotb_qqma_task_schema.py --task-json artifacts\steam_wotb_qqma_dispatch.json --output artifacts\steam_wotb_qqma_task_schema_latest.json
```

The validator rejects missing account secret refs, target product, USD price ceiling, master payment confirmation, order authorization, expired authorization, mismatched ARM ids, and raw username/password fields.

Build a guarded dry-run action plan before any visual click:

```powershell
python scripts\steam_wotb_safe_action_plan.py --grid-json artifacts\steam_wotb_samples\shop_page_grid.json --sample-metadata artifacts\steam_wotb_samples\shop_page_YYYYMMDDTHHMMSSZ.json --cell R01C01 --action open_shop_filter --output artifacts\steam_wotb_action_plan_latest.json
```

The action planner maps a cell, or a window-relative point, to an absolute window point but does not move the pointer unless explicitly run with execution flags. It refuses payment pages, order pages, purchase/payment action text, gold-only product actions, and login clicks unless `--allow-login-clicks` is explicitly provided.

When a test run explicitly authorizes login, submit the visible login form with stdin credentials so secrets are not command-line arguments:

```powershell
@"
EMAIL_FROM_TASK
PASSWORD_FROM_TASK
"@ | python scripts\steam_wotb_login_once.py --window-title-keyword "Blitz"
```

For timed reproduction runs, add a timing report path:

```powershell
@"
EMAIL_FROM_TASK
PASSWORD_FROM_TASK
"@ | python scripts\steam_wotb_login_once.py --window-title-keyword "Blitz" --timing-output artifacts\steam_wotb_login_timing_latest.json --wait-login-exit-timeout 45
```

The login script detects the visible email/password input bars from the current screenshot before typing. The default execution owner is pixel control detection (`red_error_outline`, then `dark_input_bars`) plus the detected green login button; OCR and agent-side visual review are not part of the normal click path. Unity text fields may reject normal clipboard/Unicode key packets, so WM_CHAR is now the default direct-host input path. Field clicks use the detected text anchor and a window-message click pulse before WM_CHAR input; this avoids the Unity focus race where password text can be appended to the email field. The timing report includes the detected control rectangles and centers so dry-runs are auditable without storing credentials. Do not store real credentials in scripts, runbooks, filenames, sample metadata, or shell history.

If localization fails, coordinates drift, focus is disputed, or the old-email clearing result needs visual review, write an explicit agent review packet:

```powershell
python scripts\steam_wotb_login_once.py --window-title-keyword "Blitz" --dry-run --agent-review-output artifacts\steam_wotb_agent_review\login_review_latest.json
```

The review packet saves a screenshot next to the JSON and marks `agent_review_required=true`. Use it only for failures or disputed localization because the screenshot may contain a visible email address. The agent's role is visual review and rule correction; if it identifies a new layout, fold that finding back into the pixel detection rules instead of making agent-side vision the default mouse executor.

## Safety Rules

- Use a test account for M1.
- Do not type real customer credentials during M1 sample capture.
- Do not click login unless the current run has explicit login authorization.
- Align only USD/cash purchase products. Do not target gold purchase products.
- Do not click final payment.
- Do not retry payment if any payment page appears.
- Stop on CAPTCHA, 2FA, unknown popups, or price mismatch.

For later unattended automation, login/navigation/product-location gates may be released by a task-level pre-authorization. Purchase and payment are not released globally; they require an order authorization tied to the task ID, account label, USD product, price/limit, whitelist entry, expiry, and audit screenshots.

Current direct-host test note: after switching to screenshot-detected email/password fields and WM_CHAR text input, the provided test credentials reached the lobby. The test then captured lobby, shop, and USD product-detail samples; purchase/payment actions remained blocked.
