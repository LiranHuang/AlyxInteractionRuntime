#!/usr/bin/env python3
"""Prepare a Windows M0/M1 sample-capture bundle.

The bundle contains only read-only probe, capture, recognition, grid, test, and
runbook files plus guarded M2 planning utilities. It does not buy or pay.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import zipfile
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]

DEFAULT_FILES = (
    "scripts/steam_wotb_recharge_probe.py",
    "scripts/steam_wotb_capture_sample.py",
    "scripts/steam_wotb_recharge_flow.py",
    "scripts/steam_wotb_screen_recognizer.py",
    "scripts/steam_wotb_recognize_samples.py",
    "scripts/steam_wotb_grid_overlay.py",
    "scripts/steam_wotb_safe_action_plan.py",
    "scripts/steam_wotb_purchase_planner.py",
    "scripts/steam_wotb_store_page_runner.py",
    "scripts/steam_wotb_qqma_task_schema.py",
    "scripts/steam_wotb_login_once.py",
    "scripts/test_steam_wotb_recharge_tools.py",
    "docs/steam_wotb_windows_m0_m1_runbook.md",
    "docs/steam_wotb_recharge_automation_design.md",
)


README = """# Steam WOTB Windows M0/M1 Bundle

Purpose: collect Windows host readiness and page samples for recognition.

Safety boundary:

- No real customer credentials are required.
- No payment click is required.
- Target only USD/cash purchase products. Gold-only purchase products are exclusion samples.
- Login automation is available only when explicitly authorized for a test run.
- Stop before final payment confirmation.

Run from PowerShell:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\\run_m0_m1.ps1
```

Manual commands are in `docs/steam_wotb_windows_m0_m1_runbook.md`.

Return these files to the agent:

- `artifacts/steam_wotb_probe_latest.json`
- `artifacts/steam_wotb_flow_dry_run_latest.json`
- `artifacts/steam_wotb_recognition_summary_latest.json`
- `artifacts/steam_wotb_samples/*`
"""


POWERSHELL = r"""$ErrorActionPreference = "Stop"

New-Item -ItemType Directory -Force artifacts | Out-Null
New-Item -ItemType Directory -Force artifacts\steam_wotb_samples | Out-Null

Write-Host "M0 probe: checking Windows, Steam, screenshots, and control libraries"
python scripts\steam_wotb_recharge_probe.py --pretty --output artifacts\steam_wotb_probe_latest.json

Write-Host "Dry-run: state machine boundary, no login/buy/pay"
python scripts\steam_wotb_recharge_flow.py --probe-report artifacts\steam_wotb_probe_latest.json --output artifacts\steam_wotb_flow_dry_run_latest.json

Write-Host ""
Write-Host "Open Steam and WOTB manually. For each page, press Enter to capture."
Write-Host "Do not use real customer credentials. Do not click final payment."
Write-Host "Target only USD/cash products. Gold-only purchases are exclusion samples."

$samples = @(
  @("steam_library", "Steam library or WOTB game page"),
  @("wotb_launching", "WOTB loading or launch screen"),
  @("login_page", "WOTB login page"),
  @("lobby_page", "post-login lobby with test account only"),
  @("shop_page", "shop landing page"),
  @("product_page", "USD cash product page, no purchase"),
  @("payment_page", "payment page before final click, no payment")
)

foreach ($sample in $samples) {
  $screenId = $sample[0]
  $note = $sample[1]
  Read-Host "Prepare screen [$screenId] - $note - then press Enter"
  python scripts\steam_wotb_capture_sample.py --screen-id $screenId --window-title-keyword "Tanks" --note $note
}

Write-Host "Batch recognition check"
python scripts\steam_wotb_recognize_samples.py --samples-dir artifacts\steam_wotb_samples --output artifacts\steam_wotb_recognition_summary_latest.json

Write-Host "Local tool regression"
python scripts\test_steam_wotb_recharge_tools.py

Write-Host ""
Write-Host "Done. Return artifacts\steam_wotb_probe_latest.json, artifacts\steam_wotb_flow_dry_run_latest.json,"
Write-Host "artifacts\steam_wotb_recognition_summary_latest.json, and artifacts\steam_wotb_samples\*."
"""


@dataclass
class BundleFile:
    path: str
    size_bytes: int
    sha256: str


@dataclass
class BundleManifest:
    ok: bool
    created_at: str
    bundle_dir: str
    zip_path: str
    files: list[BundleFile]
    blockers: list[str]


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def copy_required_files(output_dir: Path) -> tuple[list[BundleFile], list[str]]:
    files: list[BundleFile] = []
    blockers: list[str] = []
    for relative in DEFAULT_FILES:
        source = ROOT / relative
        target = output_dir / relative
        if not source.exists():
            blockers.append(f"Missing required file: {relative}")
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        files.append(BundleFile(relative, target.stat().st_size, sha256_file(target)))
    return files, blockers


def write_generated_files(output_dir: Path, files: list[BundleFile]) -> None:
    generated = {
        "README.md": README,
        "run_m0_m1.ps1": POWERSHELL,
    }
    for relative, content in generated.items():
        path = output_dir / relative
        path.write_text(content, encoding="utf-8", newline="\n")
        files.append(BundleFile(relative, path.stat().st_size, sha256_file(path)))


def write_zip(output_dir: Path, zip_path: Path) -> None:
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(output_dir.rglob("*")):
            if path.is_file():
                archive.write(path, path.relative_to(output_dir))


def prepare_bundle(output_dir: Path, zip_path: Path) -> BundleManifest:
    output_dir.mkdir(parents=True, exist_ok=True)
    files, blockers = copy_required_files(output_dir)
    write_generated_files(output_dir, files)
    manifest = BundleManifest(
        ok=not blockers,
        created_at=datetime.now(timezone.utc).isoformat(),
        bundle_dir=str(output_dir),
        zip_path=str(zip_path),
        files=files,
        blockers=blockers,
    )
    manifest_path = output_dir / "manifest.json"
    manifest_path.write_text(json.dumps(asdict(manifest), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    files.append(BundleFile("manifest.json", manifest_path.stat().st_size, sha256_file(manifest_path)))
    manifest.files = files
    manifest_path.write_text(json.dumps(asdict(manifest), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    write_zip(output_dir, zip_path)
    return manifest


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Prepare a Windows M0/M1 Steam WOTB sample-capture bundle.")
    parser.add_argument("--output-dir", default="artifacts/steam_wotb_windows_bundle")
    parser.add_argument("--zip-output", default="artifacts/steam_wotb_windows_bundle.zip")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    manifest = prepare_bundle(Path(args.output_dir), Path(args.zip_output))
    print(json.dumps(asdict(manifest), ensure_ascii=False, indent=2))
    return 0 if manifest.ok else 2


if __name__ == "__main__":
    raise SystemExit(main())
